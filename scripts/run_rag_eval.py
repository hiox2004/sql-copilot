"""Golden-set eval for retrieval-augmented variants: swappable example STORE and SELECTOR.

scripts/run_baseline.py hard-codes data/training/train.jsonl and the lexical selector. This runner
imports the same library functions (prompt builder, context, table selection, repair loop, guard,
verify, scoring), so prompts and scores are identical; only the example store and the selector
are options. The result JSON has the same summary and item fields as run_baseline, so
scripts/compare_runs.py reads it unchanged, plus store/selector/git fields in the summary.

Usage (database up, model server running for real runs):
    python scripts/run_rag_eval.py --examples 3 --split dev   # same as run_baseline --examples 3
    python scripts/run_rag_eval.py --store path/rows.jsonl --examples 2 --split dev --label X
    python scripts/run_rag_eval.py --selector mysel --examples 3 --split dev   # examples_v2
    python scripts/run_rag_eval.py --split test --allow-test ...         # spends the test split

Store: a jsonl file in train.jsonl row format (chat messages, JSON reply with "sql").
Selector: 'lexical' (default) is ExampleStore.top_examples. Any other name is looked up in
t2sql.retrieval.examples_v2 as select_examples(name, store_rows, question, tables, k) -> list[dict].
Each store row passed to it is {"question", "sql", "tables": [...], "template"}; returned dicts
are matched back to the store by (question, sql) and must come from the store.

Leakage: examples equal to any golden item (either split, `examples_for_eval`), or with SQL
difflib ratio > 0.9 to any golden SQL (either split), are dropped before selection.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.profile import load_profile
from t2sql.core.result_compare import results_match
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
from t2sql.retrieval.examples import (
    Example,
    ExampleStore,
    examples_for_eval,
    load_training_jsonl,
)
from t2sql.retrieval.retrieve import select_tables_with_reason
from t2sql.validation.executor import QueryTimeout, run_guarded
from t2sql.validation.golden import GoldenItem, load_all_golden
from t2sql.validation.guard import guard_sql
from t2sql.validation.splits import split_of
from t2sql.validation.verify import repair_hint, tables_in_sql, verify_sql

LEXICAL = "lexical"
NEAR_DUP_RATIO = 0.9
DEFAULT_STORE = REPO_ROOT / "data" / "training" / "train.jsonl"
# Keys that run_baseline.py writes into its summary; this runner must write them too.
RUN_BASELINE_SUMMARY_KEYS = frozenset(
    {
        "label", "mode", "split", "repair", "retries", "prerepair", "prerepaired",
        "prompt_version", "value_hints", "constrained_json", "constrained_applied",
        "examples_k", "items_with_examples", "date", "n", "json_valid_pct", "guard_pass_pct",
        "executes_pct", "execution_accuracy_pct", "by_difficulty", "latency_s",
        "avg_prompt_tokens", "errors",
    }
)  # fmt: skip
RAG_SUMMARY_KEYS = ("store_path", "store_sha256_12", "store_size", "selector", "git_head")


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))] if ordered else 0.0


def _run_prompt_version(records: list[dict]) -> str:
    """One label for the run: the per-item version, or "mixed" if items differ."""
    versions = {r["prompt_version"] for r in records}
    if len(versions) == 1:
        return versions.pop()
    return "mixed" if versions else PROMPT_VERSION


def sql_key(sql: str) -> str:
    """Normalised SQL for near-duplicate checks: case, whitespace and trailing ';' ignored."""
    return " ".join(sql.lower().split()).rstrip(";").strip()


def is_near_golden_sql(sql: str, golden_keys: Sequence[str]) -> bool:
    key = sql_key(sql)
    for gold in golden_keys:
        matcher = difflib.SequenceMatcher(None, key, gold)
        if matcher.quick_ratio() > NEAR_DUP_RATIO and matcher.ratio() > NEAR_DUP_RATIO:
            return True
    return False


def prepare_store(
    base: list[Example], split: str, all_golden: Sequence[GoldenItem]
) -> ExampleStore:
    """Leak-free store for `split`: exact-equal filter (examples_for_eval), then SQL near-dup."""
    exact_free = examples_for_eval(split, ExampleStore(base), all_golden).examples
    golden_keys = [sql_key(g.sql) for g in all_golden]
    return ExampleStore(ex for ex in exact_free if not is_near_golden_sql(ex.sql, golden_keys))


def file_fingerprint(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest()[:12], len(data)


def git_head() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def select_examples_for(
    selector: str,
    store: ExampleStore,
    question: str,
    tables: Sequence[str],
    k: int,
) -> list[Example]:
    """Pick up to k examples. 'lexical' is the run_baseline path; others use examples_v2."""
    if k <= 0 or len(store) == 0:
        return []
    if selector == LEXICAL:
        return store.top_examples(question, k=k)
    pool = list(store.examples)
    try:
        from t2sql.retrieval import examples_v2
    except ImportError as exc:
        raise SystemExit(
            f"selector {selector!r} needs src/t2sql/retrieval/examples_v2.py "
            f"(select_examples), which is missing: {exc}"
        ) from exc
    select = getattr(examples_v2, "select_examples", None)
    if select is None:
        raise SystemExit(f"examples_v2 has no select_examples(); cannot use selector {selector!r}")
    rows = [
        {"question": ex.question, "sql": ex.sql, "tables": list(ex.tables), "template": ex.template}
        for ex in pool
    ]
    picked = select(selector, rows, question, sorted(tables), k)
    by_key = {(ex.question, ex.sql): ex for ex in pool}
    out: list[Example] = []
    for row in picked[:k]:
        key = (row["question"], row["sql"])
        if key not in by_key:
            raise SystemExit(f"selector {selector!r} returned a row that is not in the store")
        out.append(by_key[key])
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--mode", choices=["all", "oracle", "retrieved"], default="all")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument(
        "--allow-test", action="store_true", help="required to run the test split (spend once)"
    )
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE, help="train.jsonl-format file")
    parser.add_argument("--selector", default=LEXICAL, help="'lexical' or an examples_v2 name")
    parser.add_argument(
        "--examples", type=int, default=3, help=f"examples per question, 0-{MAX_EXAMPLES}"
    )
    parser.add_argument("--repair", action="store_true", help="verify + repair retries")
    parser.add_argument(
        "--prerepair",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="deterministic column rename before a retry (default: on iff --repair)",
    )
    parser.add_argument("--retries", type=int, default=MAX_RETRIES, help="max repair retries")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--profile",
        default="saas",
        help="data/profiles/<id>.yaml to run against (saas, or saas_sem for the semantic views)",
    )
    parser.add_argument("--label", default="")
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument(
        "--value-hints", action="store_true", help="list allowed values of small closed columns"
    )
    parser.add_argument(
        "--constrained-json", action="store_true", help="ask the server for schema-constrained JSON"
    )
    return parser


def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not 0 <= args.examples <= MAX_EXAMPLES:
        parser.error(f"--examples must be between 0 and {MAX_EXAMPLES}")
    if args.examples and args.split == "all":
        parser.error("--examples needs --split dev or test (examples are split-aware)")
    if args.split == "test" and not args.allow_test:
        parser.error("the test split is spent once: rerun with --allow-test")
    if args.prerepair is None:
        args.prerepair = args.repair


def build_summary(records: list[dict], cfg: dict[str, Any]) -> dict[str, Any]:
    total = len(records)
    pct = lambda k: 100 * sum(1 for r in records if r.get(k)) / total  # noqa: E731
    seconds = [r["seconds"] for r in records]
    by_diff: dict[str, list[bool]] = defaultdict(list)
    for r in records:
        by_diff[r["difficulty"]].append(bool(r.get("match")))
    return {
        "label": cfg["label"],
        "mode": cfg["mode"],
        "split": cfg["split"],
        "repair": cfg["repair"],
        "retries": cfg["retries"] if cfg["repair"] else 0,
        "prerepair": cfg["prerepair"],
        "prerepaired": sum(1 for r in records if r.get("prerepaired")),
        "prompt_version": _run_prompt_version(records),
        "value_hints": cfg["value_hints"],
        "constrained_json": cfg["constrained_json"],
        "constrained_applied": sum(1 for r in records if r.get("constrained")),
        "examples_k": cfg["examples"],
        "items_with_examples": sum(1 for r in records if r["examples_rendered"]),
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "n": total,
        "json_valid_pct": round(pct("json_ok"), 1),
        "guard_pass_pct": round(pct("guard_ok"), 1),
        "executes_pct": round(pct("exec_ok"), 1),
        "execution_accuracy_pct": round(pct("match"), 1),
        "by_difficulty": {d: f"{sum(v)}/{len(v)}" for d, v in sorted(by_diff.items())},
        "latency_s": {
            "p50": round(statistics.median(seconds), 2) if seconds else 0.0,
            "p95": round(percentile(seconds, 0.95), 2),
        },
        "avg_prompt_tokens": round(
            statistics.mean(tokens)
            if (tokens := [r["prompt_tokens"] for r in records if r.get("prompt_tokens")])
            else 0,
            0,
        ),
        "errors": Counter(r["error"] for r in records if r.get("error")).most_common(8),
        # RAG-specific fields (extra keys; compare_runs ignores them)
        "store_path": cfg["store_path"],
        "store_sha256_12": cfg["store_sha256_12"],
        "store_size": cfg["store_size"],
        "selector": cfg["selector"],
        "git_head": cfg["git_head"],
    }


def evaluate_item(
    conn: psycopg.Connection,
    item: GoldenItem,
    cfg: dict[str, Any],
    *,
    schema: Any,
    dictionary: Any,
    dialect: Any,
    store: ExampleStore,
    model_chat: Callable[..., Any] = chat,
) -> dict:
    """One golden item through the same funnel as run_baseline.py. Returns the item record."""
    known = set(dictionary.tables)
    guard_kwargs = {
        "dialect": dialect,
        "allowed_tables": known,
        "blocked_columns": dictionary.blocked_columns(),
    }
    verify_kwargs = dict(guard_kwargs)
    settings: Settings = cfg["settings"]
    args = cfg["args"]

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
    shown = select_examples_for(
        args.selector, store, item.question, sorted(tables or ()), args.examples
    )
    messages = build_messages(item.question, context, settings.ref_now, shown or None)
    record["examples_used"] = len(shown)
    record["prompt_version"] = prompt_version(shown or None)
    record["examples_rendered"] = record["prompt_version"] == PROMPT_VERSION_WITH_EXAMPLES
    replies: list[Any] = []

    def ask(msgs, replies=replies):
        reply = model_chat(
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
    outcome = generate_with_repair(
        messages,
        ask=ask,
        verify=verify,
        hint=hint,
        max_retries=args.retries if args.repair else 0,
        prerepair=rewriter if args.prerepair else None,
    )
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
    record["retries_used"] = max(len(outcome.attempts) - 1, 0)
    record["prerepaired"] = outcome.prerepaired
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
            record["stage"] = "verify"
            record["error"] = "verify:" + outcome.attempts[-1].error[:150]
    else:
        record["raw"] = replies[-1].text[:200]
    record["first_try_ok"] = outcome.attempts[0].error == "" if outcome.attempts else False
    return record


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_args(parser, args)
    if args.split == "test":
        print(
            "WARNING: running the TEST split. It is meant to be spent once, for final numbers.",
            file=sys.stderr,
        )
    if args.selector != LEXICAL and not args.examples:
        parser.error("--selector only matters with --examples K > 0")
    label = args.label or f"rag_{args.mode}_k{args.examples}_{args.selector}"
    if args.profile != "saas" and not args.label:
        label = f"{label}_{args.profile}"  # keep the default saas labels unchanged

    settings = Settings.from_env()
    profile = load_profile(REPO_ROOT / "data" / "profiles" / f"{args.profile}.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    all_golden = load_all_golden(REPO_ROOT / "data" / "eval" / "golden")
    golden = all_golden
    if args.split != "all":
        golden = [g for g in golden if split_of(g.template) == args.split]

    store = ExampleStore([])
    store_fp, store_size = ("none", 0)
    if args.examples:
        store_path = args.store if args.store.is_absolute() else REPO_ROOT / args.store
        if not store_path.is_file():
            parser.error(f"store not found: {store_path}")
        store_fp, store_size = file_fingerprint(store_path)
        store = prepare_store(load_training_jsonl(store_path), args.split, all_golden)
        print(f"store: {len(store)} examples after leak filter", flush=True)
    if args.limit:
        golden = golden[: args.limit]

    cfg = {
        "label": label,
        "mode": args.mode,
        "split": args.split,
        "repair": args.repair,
        "retries": args.retries,
        "prerepair": args.prerepair,
        "value_hints": args.value_hints,
        "constrained_json": args.constrained_json,
        "examples": args.examples,
        "store_path": str(args.store) if args.examples else "none",
        "store_sha256_12": store_fp,
        "store_size": store_size,
        "selector": args.selector if args.examples else "none",
        "git_head": git_head(),
        "settings": settings,
        "args": args,
    }
    records = []
    try:
        with psycopg.connect(settings.ro_dsn) as conn:
            schema = dialect.introspect(
                conn, profile.schema_name, include_views=profile.include_views
            )
            for n, item in enumerate(golden, 1):
                record = evaluate_item(
                    conn,
                    item,
                    cfg,
                    schema=schema,
                    dictionary=dictionary,
                    dialect=dialect,
                    store=store,
                )
                records.append(record)
                flag = "MATCH" if record.get("match") else record["stage"]
                print(
                    f"[{n}/{len(golden)}] {item.id}: {flag} ({record['seconds']:.1f}s)", flush=True
                )
    except ModelServerError as exc:
        print(f"model server problem: {exc}", file=sys.stderr)
        return 1

    summary = build_summary(records, cfg)
    out_dir = REPO_ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{label}.json").write_text(
        json.dumps({"summary": summary, "items": records}, indent=2, default=str), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
