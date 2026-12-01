"""Self-consistency experiment on the DEV split: does agreement with the model's own samples flag
wrong greedy answers?

For each dev item the prompt is built exactly as scripts/run_rag_eval.py builds it for
`--mode retrieved --selector hybrid --examples 3` (same retrieval, same example store, same
t2sql.generation.prompt.build_messages, same client). Then:
  1. greedy answer: read from an existing run JSON (default eval/results/rag_b1_hybrid_ex3.json),
     or regenerated at temperature 0 with --regenerate-greedy;
  2. N sampled answers at --temperature (default 0.7);
  3. every answer goes through guard_sql then run_guarded (read-only role). Failures are kept as
     disagreeing answers;
  4. agreement, result clusters and the majority-vote answer are computed by
     t2sql.core.consistency (pure logic).

Cost: about 136 dev items x N samples x ~5 s per answer on the 4B model (N=3: about 35 min, plus
cooling pauses). Run it as one announced GPU job, with the model server up and the DB running.

Usage:
    python scripts/run_consistency_eval.py --label s1                  # model server + DB up
    python scripts/run_consistency_eval.py --label s1 --resume         # continue after a stop
    python scripts/run_consistency_eval.py --label s1 --cool-every 20 --cool-seconds 120
    python scripts/run_consistency_eval.py --analyze eval/results/consistency_s1.json  # offline
    # prompt v4 (refusal contract), rows stored, 200-token replies, greedy from the v4 run:
    python scripts/run_consistency_eval.py --label v4_rows --refusal-contract --max-tokens 200 \
        --greedy-from eval/results/rag_b1_hybrid_ex3_v4.json --cool-every 20 --cool-seconds 120

Output: eval/results/consistency_<label>.json (summary + items). While running, each item is
appended to eval/results/consistency_<label>.partial.jsonl so --resume can skip finished items.
The chat call has no seed, so sampled answers are not reproducible; the partial file keeps them.

Each answer stores its status (ok, guard, exec, timeout, no_json, truncated, refused), its SQL,
its first ROWS_STORED result rows (JSON-safe) and whether its FULL result matched the greedy
result (`matches_greedy`, computed in-run with results_match). A failed sample never matches; it is
counted in the summary's sample_failure_rate so it cannot hide as an ordinary disagreement.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import run_rag_eval as rre  # noqa: E402  (same helpers as the RAG runner; no copies)

from t2sql.core.config import REPO_ROOT, Settings  # noqa: E402
from t2sql.core.consistency import (  # noqa: E402
    Answer,
    agreement_counts,
    analyze_items,
    cluster_by_rows,
    majority_answer,
    same_rows,
)
from t2sql.core.profile import load_profile  # noqa: E402
from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.generation.client import (  # noqa: E402
    ModelServerError,
    chat,
    is_refusal,
    parse_model_json,
)
from t2sql.generation.prompt import (  # noqa: E402
    MAX_EXAMPLES,
    REFUSAL_OUTPUT_SCHEMA,
    build_messages,
)
from t2sql.retrieval.context import render_context  # noqa: E402
from t2sql.retrieval.dictionary import load_dictionary  # noqa: E402
from t2sql.retrieval.examples import load_training_jsonl  # noqa: E402
from t2sql.retrieval.retrieve import select_tables_with_reason  # noqa: E402
from t2sql.validation.executor import QueryTimeout, run_guarded  # noqa: E402
from t2sql.validation.golden import GoldenItem  # noqa: E402
from t2sql.validation.guard import GuardViolation, guard_sql  # noqa: E402
from t2sql.validation.placeholder import is_placeholder  # noqa: E402

DEFAULT_GREEDY = REPO_ROOT / "eval" / "results" / "rag_b1_hybrid_ex3.json"
DEFAULT_STORE = REPO_ROOT / "data" / "training" / "examples_b1.jsonl"
RESULTS = REPO_ROOT / "eval" / "results"
HEADER_KEY = "_header"
ROWS_STORED = 50  # result rows kept per answer in the output (the full match is kept as a flag)
# Config that a resumed run must match exactly, or the partial file mixes two experiments.
CONFIG_KEYS = (
    "split",
    "n_samples",
    "temperature",
    "selector",
    "examples",
    "store_sha256_12",
    "greedy_source",
    "max_tokens",
    "refusal_contract",
)
FAILED_STATUSES = ("guard", "exec", "timeout", "no_json", "truncated")


def json_rows(rows: Sequence[Sequence[Any]] | None) -> list[list[Any]] | None:
    """The first ROWS_STORED rows as plain JSON values (Decimal, date, ... become strings)."""
    if rows is None:
        return None
    return json.loads(json.dumps([list(r) for r in rows[:ROWS_STORED]], default=str))


def execute_answer(
    conn: psycopg.Connection, sql: str | None, guard_kwargs: dict[str, Any]
) -> tuple[Answer, str]:
    """Guard then read-only execution. Returns (Answer, status); status is 'ok' or the failure."""
    if sql is None:
        return Answer(None), "no_json"
    try:
        approved = guard_sql(sql, **guard_kwargs).sql
    except GuardViolation:
        return Answer(None), "guard"
    try:
        result = run_guarded(conn, approved)
    except QueryTimeout:
        return Answer(None), "timeout"
    except psycopg.Error:
        conn.rollback()
        return Answer(None), "exec"
    return Answer(tuple(tuple(row) for row in result.rows)), "ok"


def greedy_from_run(run: dict[str, Any], item_id: str) -> str | None:
    """SQL of the greedy answer in an existing run JSON (None if that item had no usable SQL)."""
    rec = run["by_id"].get(item_id)
    return rec.get("sql") if rec else None


def load_run(path: Path, args: argparse.Namespace, store_fp: str) -> dict[str, Any]:
    """Greedy answers from a run JSON; refuses a run made with another prompt, store or selector."""
    data = json.loads(path.read_text(encoding="utf-8"))
    summary = data["summary"]
    expect = {
        "mode": "retrieved",
        "selector": args.selector,
        "examples_k": args.examples,
        "store_sha256_12": store_fp,
        "split": "dev",
    }
    for key, want in expect.items():
        if summary.get(key) != want:
            raise SystemExit(
                f"{path.name}: summary {key}={summary.get(key)!r}, need {want!r} "
                "(the greedy answers must come from the same prompt as the samples)"
            )
    # A v3 run has no refusal_contract key (False); a v4 run must match the flag.
    if bool(summary.get("refusal_contract", False)) != args.refusal_contract:
        raise SystemExit(
            f"{path.name}: refusal_contract={summary.get('refusal_contract', False)}, "
            f"need {args.refusal_contract} (greedy and samples must use the same prompt)"
        )
    return {
        "by_id": {r["id"]: r for r in data["items"]},
        "source": path.name,
        "summary_label": summary.get("label"),
    }


def read_partial(path: Path) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    header: dict[str, Any] | None = None
    done: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return None, done
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if HEADER_KEY in row:
            header = row[HEADER_KEY]
        else:
            done[row["id"]] = row
    return header, done


def item_record(
    item: GoldenItem,
    *,
    greedy: Answer,
    greedy_status: str,
    greedy_sql: str | None,
    greedy_json_match: bool | None,
    expected: Sequence[Sequence[Any]],
    samples: list[tuple[Answer, str, str | None, float]],
    seconds: float,
    sample_seconds: float = 0.0,
) -> dict[str, Any]:
    """One output record. `samples` holds (Answer, status, sql, seconds) per sampled reply."""
    answers = [greedy, *(a for a, _, _, _ in samples)]
    sample_answers = [a for a, _, _, _ in samples]
    hits, total = agreement_counts(greedy, sample_answers, order_matters=item.order_matters)
    clusters = cluster_by_rows(answers, order_matters=item.order_matters)
    maj = majority_answer(answers, order_matters=item.order_matters)
    majority_correct = maj is not None and same_rows(
        expected, answers[maj].rows, order_matters=item.order_matters
    )
    sample_records = []
    for answer, status, sql, secs in samples:
        matches = greedy.ok and same_rows(
            greedy.rows, answer.rows, order_matters=item.order_matters
        )
        sample_records.append(
            {
                "status": status,
                "sql": sql,
                "row_count": len(answer.rows) if answer.ok else None,
                "rows": json_rows(answer.rows),
                "matches_greedy": bool(matches),
                "seconds": round(secs, 2),
            }
        )
    return {
        "id": item.id,
        "template": item.template,
        "difficulty": item.difficulty,
        "greedy_correct": same_rows(expected, greedy.rows, order_matters=item.order_matters),
        "greedy_json_match": greedy_json_match,
        "greedy_status": greedy_status,
        "greedy_sql": greedy_sql,
        "greedy_row_count": len(greedy.rows) if greedy.ok else None,
        "greedy_rows": json_rows(greedy.rows),
        "agreement_hits": hits,
        "n_answers": total,
        "agreement": round(hits / total, 4),
        "n_clusters": len(clusters),
        "majority_correct": majority_correct,
        "majority_index": maj,
        "samples": sample_records,
        "seconds": round(seconds, 2),
        "sample_seconds": round(sample_seconds, 2),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--analyze", type=Path, help="offline report on a result JSON or partial JSONL")
    p.add_argument(
        "--split",
        choices=["dev", "test", "hard", "northwind"],
        default="dev",
        help="dev is free; test, hard and northwind are held-out: spent once, need --allow-test, "
        "--regenerate-greedy and an explicit --label (entry 050)",
    )
    p.add_argument(
        "--allow-test", action="store_true", help="required for a held-out split (one spend)"
    )
    p.add_argument(
        "--force-respend",
        action="store_true",
        help="with --allow-test: spend a held-out set again (the ledger row is marked forced)",
    )
    p.add_argument(
        "--profile",
        default="saas",
        help="data/profiles/<id>.yaml (northwind for the Northwind set; must equal PROFILE_ID)",
    )
    p.add_argument("--n-samples", type=int, default=3, help="extra sampled answers per item")
    p.add_argument("--temperature", type=float, default=0.7)
    p.add_argument("--max-tokens", type=int, default=512)
    p.add_argument("--limit", type=int, default=0, help="first N dev items only (0 = all)")
    p.add_argument(
        "--label",
        default=None,
        help="file label: eval/results/consistency_<label> (default dev; required for held-out)",
    )
    p.add_argument("--out", type=Path, default=None, help="final JSON path (default by label)")
    p.add_argument("--resume", action="store_true", help="skip items already in the partial file")
    p.add_argument("--sleep-between-items", type=float, default=0.0, help="seconds after each item")
    p.add_argument("--cool-every", type=int, default=0, help="pause after every K items (0 = off)")
    p.add_argument("--cool-seconds", type=float, default=0.0, help="length of each cooling pause")
    p.add_argument("--greedy-from", type=Path, default=DEFAULT_GREEDY, help="run JSON for greedy")
    p.add_argument(
        "--regenerate-greedy",
        action="store_true",
        help="ignore --greedy-from and generate the greedy answer at temperature 0",
    )
    p.add_argument("--store", type=Path, default=DEFAULT_STORE, help="train.jsonl-format file")
    p.add_argument("--selector", default="hybrid", help="examples_v2 selector (as run_rag_eval)")
    p.add_argument("--examples", type=int, default=3, help=f"examples per prompt, 0-{MAX_EXAMPLES}")
    p.add_argument(
        "--placeholder-guard",
        action="store_true",
        help="stand-in SQL counts as a refusal, not an execution, as in the pipeline with the "
        "contract on (required for held-out runs; off keeps dev runs identical)",
    )
    p.add_argument(
        "--refusal-contract",
        action="store_true",
        help="prompt v4 (the model may refuse: sql '' plus a reason); off = v3 as in entry 029",
    )
    return p


def sample_stats(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Counts of sample statuses, the failure rate (failed = not ok, refusals counted apart),
    and sampling latency per question. Failed samples stay in the agreement as non-matches; this
    block is where they become visible."""
    statuses = [s["status"] for it in items for s in it["samples"]]
    total = len(statuses)
    by_status: dict[str, int] = {}
    for st in statuses:
        by_status[st] = by_status.get(st, 0) + 1
    failed = sum(by_status.get(st, 0) for st in FAILED_STATUSES)
    secs = [it["sample_seconds"] for it in items if "sample_seconds" in it]
    return {
        "samples": total,
        "by_status": dict(sorted(by_status.items())),
        "failed": failed,
        "failure_rate": round(failed / total, 4) if total else None,
        "refused": by_status.get("refused", 0),
        "items_with_any_failed_sample": sum(
            1 for it in items if any(s["status"] in FAILED_STATUSES for s in it["samples"])
        ),
        "sample_seconds_per_question_mean": round(sum(secs) / len(secs), 2) if secs else None,
    }


def print_report(report: dict[str, Any]) -> None:
    print(json.dumps(report, indent=2))


def run_analyze(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        items = [json.loads(x) for x in text.splitlines() if x.strip() and HEADER_KEY not in x]
    else:
        items = json.loads(text)["items"]
    print_report(analyze_items(items))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.analyze is not None:
        return run_analyze(args.analyze)
    if not 1 <= args.n_samples <= 10:
        parser.error("--n-samples must be between 1 and 10")
    if not 0 <= args.examples <= MAX_EXAMPLES:
        parser.error(f"--examples must be between 0 and {MAX_EXAMPLES}")
    if args.selector != rre.LEXICAL and not args.examples:
        parser.error("--selector only matters with --examples K > 0")
    if args.cool_every < 0 or args.cool_seconds < 0 or args.sleep_between_items < 0:
        parser.error("pause options must not be negative")
    held_out = args.split in rre.HELD_OUT_SPLITS and args.split != "all"
    if args.split != "dev" and not held_out:
        parser.error(f"split {args.split!r} is not supported here")
    if held_out:
        if not (args.refusal_contract and args.placeholder_guard):
            parser.error("held-out runs use prompt v4: --refusal-contract --placeholder-guard")
        if not args.allow_test:
            parser.error(f"the {args.split} split is spent once: rerun with --allow-test")
        if not args.regenerate_greedy:
            parser.error(
                "held-out runs make their own greedy answer (--regenerate-greedy): a greedy run "
                "file would be a second spend of the same set"
            )
        if args.label is None:
            parser.error("held-out runs need an explicit --label (no overwrite of dev files)")
    if args.split == "northwind":
        if args.examples:
            parser.error("northwind has no example store: zero-shot only, --examples 0 (entry 050)")
        if args.profile != "northwind":
            parser.error("the northwind split needs --profile northwind")
    label = args.label or "dev"

    settings = Settings.from_env()
    if held_out and settings.profile_id != args.profile:
        parser.error(
            f"PROFILE_ID={settings.profile_id!r} but --profile {args.profile!r}: the database and "
            "the profile must be the same for a held-out run"
        )
    profile = load_profile(REPO_ROOT / "data" / "profiles" / f"{args.profile}.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    golden, all_golden = rre.load_eval_items(args.split, REPO_ROOT)
    if args.limit:
        golden = golden[: args.limit]
    # The profile's own "today" (Northwind is 1998); REF_NOW, when set, still wins.
    ref_now = settings.ref_now if os.environ.get("REF_NOW", "").strip() else profile.ref_now

    store_path = args.store if args.store.is_absolute() else REPO_ROOT / args.store
    if not store_path.is_file():
        parser.error(f"store not found: {store_path}")
    store_fp, _ = rre.file_fingerprint(store_path)
    store = rre.prepare_store(load_training_jsonl(store_path), args.split, all_golden)

    greedy_run = None
    if not args.regenerate_greedy:
        greedy_path = (
            args.greedy_from if args.greedy_from.is_absolute() else REPO_ROOT / args.greedy_from
        )
        greedy_run = load_run(greedy_path, args, store_fp)
        greedy_source = greedy_run["source"]
    else:
        greedy_source = "regenerated_temperature_0"

    out_path = args.out or RESULTS / f"consistency_{label}.json"
    partial_path = out_path.parent / f"{out_path.stem}.partial.jsonl"
    config = {
        "split": args.split,
        "profile": args.profile,
        "n_samples": args.n_samples,
        "temperature": args.temperature,
        "selector": args.selector,
        "examples": args.examples,
        "store_sha256_12": store_fp,
        "greedy_source": greedy_source,
        "max_tokens": args.max_tokens,
        "refusal_contract": args.refusal_contract,
        "placeholder_guard": args.placeholder_guard,
    }
    prior: dict[str, dict[str, Any]] = {}
    if held_out:
        # Ledger first, before any model call. A fresh start records the spend; a resume must
        # continue a spend that is already recorded (a crash is never a free re-run).
        try:
            from t2sql.core import test_ledger
        except ImportError as exc:
            raise SystemExit(f"held-out runs need t2sql.core.test_ledger: {exc}") from exc
        model_file = Path(os.environ.get("MODEL", "")).name
        if not model_file:
            raise SystemExit("held-out runs need the served model file: set MODEL")
        ledger_config = {
            **config,
            "target": args.split,
            "runner": "run_consistency_eval",
            "model": model_file,
            "llm_base_url": settings.llm_base_url,
            "ref_now": ref_now.isoformat(),
            "examples": args.examples,
        }
        if partial_path.exists() and args.resume:
            if not test_ledger.has_spend(ledger_config):
                raise SystemExit(
                    "resume refused: no ledger row for this config, so the partial file is not "
                    "a recorded spend (check eval/TEST_SPENDS.jsonl and the partial file)"
                )
        elif not partial_path.exists():
            try:
                test_ledger.check_and_record(
                    ledger_config,
                    f"consistency {label}",
                    force=args.force_respend,
                )
            except test_ledger.TestSpendError as exc:
                print(f"held-out split refused by the ledger: {exc}", file=sys.stderr)
                return 1
    if partial_path.exists():
        header, prior = read_partial(partial_path)
        if not args.resume:
            raise SystemExit(f"{partial_path} exists; pass --resume to continue or remove it")
        if header is None or any(header.get(k) != config[k] for k in CONFIG_KEYS):
            raise SystemExit(f"{partial_path} was written with a different config; refusing")
    elif args.resume:
        print("no partial file yet; starting fresh", file=sys.stderr)
    if not partial_path.exists():
        RESULTS.mkdir(parents=True, exist_ok=True)
        partial_path.write_text(json.dumps({HEADER_KEY: config}) + "\n", encoding="utf-8")

    print(
        f"items: {len(golden)} {args.split}, {len(prior)} already done, "
        f"store: {len(store)} examples",
        flush=True,
    )
    guard_kwargs = {
        "dialect": dialect,
        "allowed_tables": set(dictionary.tables),
        "blocked_columns": dictionary.blocked_columns(),
    }
    new_done = 0
    try:
        with psycopg.connect(settings.ro_dsn) as conn:
            schema = dialect.introspect(conn, profile.schema_name)
            for n, item in enumerate(golden, 1):
                if item.id in prior:
                    continue
                started = time.perf_counter()
                expected = run_guarded(conn, guard_sql(item.sql, **guard_kwargs).sql).rows

                picked, fallback = select_tables_with_reason(item.question, schema, dictionary)
                tables = set(picked) or None
                context = render_context(
                    schema, dictionary, ref_now, tables, catalog=fallback
                )
                shown = rre.select_examples_for(
                    args.selector, store, item.question, sorted(tables or ()), args.examples
                )
                messages = build_messages(
                    item.question,
                    context,
                    ref_now,
                    shown or None,
                    refusal_contract=args.refusal_contract,
                )
                chat_kwargs: dict[str, Any] = (
                    {"json_schema": REFUSAL_OUTPUT_SCHEMA} if args.refusal_contract else {}
                )

                # Greedy answer
                greedy_json_match = None
                greedy_refused = False
                if greedy_run is not None:
                    greedy_sql = greedy_from_run(greedy_run, item.id)
                    rec = greedy_run["by_id"].get(item.id, {})
                    greedy_json_match = rec.get("match")
                    greedy_refused = bool(rec.get("refused"))
                else:
                    reply = chat(
                        settings.llm_base_url,
                        messages,
                        max_tokens=args.max_tokens,
                        temperature=0.0,
                        **chat_kwargs,
                    )
                    data = parse_model_json(reply.text, allow_refusal=args.refusal_contract)
                    greedy_sql = data["sql"] if data else None
                    greedy_refused = bool(data) and args.refusal_contract and is_refusal(data)
                    if data and args.placeholder_guard and not greedy_refused:
                        greedy_refused = is_placeholder(greedy_sql or "", dialect.sqlglot_name)[0]
                if greedy_refused:
                    greedy, greedy_status = Answer(None), "refused"
                else:
                    greedy, greedy_status = execute_answer(conn, greedy_sql, guard_kwargs)

                # Sampled answers: each reply is one sample, failed or not.
                samples: list[tuple[Answer, str, str | None, float]] = []
                for _ in range(args.n_samples):
                    reply = chat(
                        settings.llm_base_url,
                        messages,
                        max_tokens=args.max_tokens,
                        temperature=args.temperature,
                        **chat_kwargs,
                    )
                    data = parse_model_json(reply.text, allow_refusal=args.refusal_contract)
                    sql = data["sql"] if data else None
                    if reply.finish_reason == "length":
                        # Cut off at max_tokens: the JSON is incomplete, so it is a failure.
                        answer, status = Answer(None), "truncated"
                    elif data is not None and args.refusal_contract and is_refusal(data):
                        answer, status = Answer(None), "refused"
                    elif (
                        args.placeholder_guard
                        and sql
                        and is_placeholder(sql, dialect.sqlglot_name)[0]
                    ):
                        answer, status = Answer(None), "refused"
                    else:
                        answer, status = execute_answer(conn, sql, guard_kwargs)
                    samples.append((answer, status, sql, reply.seconds))

                record = item_record(
                    item,
                    greedy=greedy,
                    greedy_status=greedy_status,
                    greedy_sql=greedy_sql,
                    greedy_json_match=greedy_json_match,
                    expected=expected,
                    samples=samples,
                    seconds=time.perf_counter() - started,
                    sample_seconds=sum(s[3] for s in samples),
                )
                with partial_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, default=str) + "\n")
                prior[item.id] = record
                new_done += 1
                print(
                    f"[{n}/{len(golden)}] {item.id}: agree {record['agreement_hits']}/"
                    f"{record['n_answers']} greedy={'ok' if record['greedy_correct'] else 'X'} "
                    f"maj={'ok' if record['majority_correct'] else 'X'} "
                    f"({record['seconds']:.1f}s)",
                    flush=True,
                )
                if args.cool_every and new_done % args.cool_every == 0 and n < len(golden):
                    print(f"cooling pause {args.cool_seconds:.0f}s", flush=True)
                    time.sleep(args.cool_seconds)
                elif args.sleep_between_items:
                    time.sleep(args.sleep_between_items)
    except ModelServerError as exc:
        print(f"model server problem: {exc}. Rerun with --resume to continue.", file=sys.stderr)
        return 1

    items = [prior[g.id] for g in golden if g.id in prior]
    summary = {
        "label": label,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_head": rre.git_head(),
        "config": config,
        "n": len(items),
        "greedy_source_run": greedy_run["summary_label"] if greedy_run else None,
        "greedy_json_match_disagreements": sum(
            1
            for r in items
            if r["greedy_json_match"] is not None and r["greedy_json_match"] != r["greedy_correct"]
        ),
        "sample_stats": sample_stats(items),
        "analysis": analyze_items(items) if items else None,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"summary": summary, "items": items}, indent=2, default=str), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, default=str))
    print(f"wrote {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
