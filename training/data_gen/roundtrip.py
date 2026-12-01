"""Round-trip consistency check for verbalized questions.

For each sampled gold SQL and each candidate question: build the serving prompt (gold tables plus
1-2 distractors, as production shows them), ask the model, guard and run its SQL, run the gold SQL,
and compare rows. A question that makes the model reach the same rows is "pass".

Status meanings (per question):
- pass:  model rows match gold rows.
- fail:  the model SQL ran but the rows differ, OR the reply was unusable, refused or failed.
- error: the GOLD SQL itself could not run (the question is not to blame; excluded from rates).

A fail can mean the question drifted from the SQL, or that the 4B model simply got it wrong. To
tell them apart, compare with the template question for the same SQL (pool.jsonl, same SQL, written
from the template and therefore faithful): if the model also fails the template question on that
SQL, the SQL is hard for the model and the paraphrase is not to blame.

Usage:  python -m training.data_gen.roundtrip --n 40 --per-sql 2
Needs the database (127.0.0.1) and the model server (LLM_BASE_URL). Calls are sequential.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from t2sql.core.result_compare import results_match
from t2sql.generation.client import ModelServerError, parse_model_json
from t2sql.generation.prompt import build_messages
from t2sql.retrieval.bm25 import rank_tables
from t2sql.retrieval.context import render_context

ROUNDTRIP_SEED = 0
DISTRACTORS = (1, 2)  # 1-2 distractor tables, as the training context builder does
RANK_K = 6
MAX_CONSECUTIVE_SERVER_ERRORS = 5
PASS, FAIL, ERROR = "pass", "fail", "error"
RT_PASS, RT_FAIL, RT_UNTESTED = "pass", "fail", "untested"
TEMPLATE_STYLE = "template"
SERVER_REASON_PREFIX = "model server"


def pick_distractors(
    gold: Sequence[str], ranked: Sequence[str], all_tables: Sequence[str], rng_key: str
) -> list[str]:
    """1-2 non-gold tables: top-ranked first, filled from a seeded sample if ranking runs short."""
    rng = random.Random(f"{ROUNDTRIP_SEED}:{rng_key}")
    n = rng.randint(*DISTRACTORS)
    picked = [t for t in ranked if t not in gold][:n]
    if len(picked) < n:
        rest = sorted(t for t in all_tables if t not in gold and t not in picked)
        picked += rng.sample(rest, min(n - len(picked), len(rest)))
    return picked


def serving_messages(
    question: str, gold: Sequence[str], sql: str, schema: Any, dictionary: Any, ref_now: Any
) -> list[dict[str, str]]:
    """The production prompt: shared builder, shared context renderer, gold plus distractors."""
    ranked = rank_tables(question, schema, dictionary, RANK_K)
    all_tables = [t.name for t in schema.tables]
    distractors = pick_distractors(gold, ranked, all_tables, f"{sql}|{question}")
    tables = set(gold) | set(distractors)
    context = render_context(schema, dictionary, ref_now, tables)
    return build_messages(question, context, ref_now)


@dataclass(frozen=True)
class Case:
    sql: str
    question: str
    style: str
    pattern: str


def evaluate_candidate(
    case: Case,
    messages: Sequence[dict[str, str]],
    ask: Callable[[Sequence[dict[str, str]]], str],
    run_sql: Callable[[str], Sequence[Sequence[Any]]],
    gold_rows: Sequence[Sequence[Any]] | None,
    gold_error: str | None,
) -> dict[str, Any]:
    """Score one question. `run_sql` is guard_sql + run_guarded (raises on refusal or error)."""
    base: dict[str, Any] = {
        "sql": case.sql,
        "question": case.question,
        "style": case.style,
        "pattern": case.pattern,
        "model_sql": None,
    }
    if gold_error is not None:
        return {**base, "status": ERROR, "reason": f"gold: {gold_error}"}
    try:
        reply = ask(messages)
    except ModelServerError as exc:
        return {**base, "status": FAIL, "reason": f"{SERVER_REASON_PREFIX}: {exc}"[:200]}
    data = parse_model_json(reply)
    if data is None:
        return {**base, "status": FAIL, "reason": "unparseable reply"}
    base["model_sql"] = data["sql"]
    try:
        rows = run_sql(data["sql"])
    except Exception as exc:  # guard refusal, SQL error or timeout: all count as a failed answer
        return {**base, "status": FAIL, "reason": f"model sql: {type(exc).__name__}: {exc}"[:200]}
    order_matters = "ORDER BY" in case.sql.upper()
    if results_match(gold_rows or [], rows, order_matters=order_matters):
        return {**base, "status": PASS, "reason": ""}
    return {**base, "status": FAIL, "reason": "rows differ"}


def gold_result(
    sql: str, run_sql: Callable[[str], Sequence[Sequence[Any]]]
) -> tuple[Sequence[Sequence[Any]] | None, str | None]:
    try:
        return run_sql(sql), None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"[:200]


def sample_sqls(rows: Sequence[dict[str, Any]], n: int, seed: int) -> list[dict[str, Any]]:
    """Seeded sample of verbalized rows that have at least one candidate, in a stable order."""
    usable = sorted((r for r in rows if r.get("candidates")), key=lambda r: r["sql"])
    return random.Random(seed).sample(usable, min(n, len(usable)))


def pick_candidates(row: dict[str, Any], per_sql: int, seed: int) -> list[dict[str, str]]:
    cands = list(row["candidates"])
    rng = random.Random(f"{seed}:{row['sql']}")
    return rng.sample(cands, min(per_sql, len(cands)))


def roundtrip_filter(
    rows: Iterable[dict[str, Any]], report: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Copy of `rows` where each candidate gets 'rt': 'pass' | 'fail' | 'untested'. Nothing is
    deleted: the caller decides what to keep (research 005: keep up to 30% of failures as hard
    cases). Gold-side errors and candidates missing from the report are 'untested'."""
    index = {(rec["sql"], rec["question"]): rec for rec in report}
    out: list[dict[str, Any]] = []
    for row in rows:
        cands = []
        for cand in row.get("candidates", []):
            rec = index.get((row["sql"], cand["question"]))
            if rec is None or rec["status"] == ERROR:
                tag = RT_UNTESTED
            elif rec["status"] == PASS:
                tag = RT_PASS
            else:
                tag = RT_FAIL
            cands.append({**cand, "rt": tag})
        out.append({**row, "candidates": cands})
    return out


def summarize(report: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Pass rates over tested rows (gold-side errors excluded), overall, by style and by pattern."""

    def rate(recs: list[dict[str, Any]]) -> dict[str, Any]:
        counts = Counter(r["status"] for r in recs)
        tested = counts[PASS] + counts[FAIL]
        return {
            "n": len(recs),
            "pass": counts[PASS],
            "fail": counts[FAIL],
            "error": counts[ERROR],
            "pass_rate": round(counts[PASS] / tested, 3) if tested else None,
        }

    by_style: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_pattern: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in report:
        by_style[rec["style"]].append(rec)
        by_pattern[rec["pattern"]].append(rec)
    return {
        "overall": rate(list(report)),
        "by_style": {k: rate(v) for k, v in sorted(by_style.items())},
        "by_pattern": {k: rate(v) for k, v in sorted(by_pattern.items())},
    }


def load_jsonl_tolerant(path: Path) -> list[dict[str, Any]]:
    """Reads a file another job is still appending to: a half-written last line is skipped."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def main(argv: list[str] | None = None) -> int:
    from training.data_gen.profile_args import add_profile_argument, load_active_profile

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=40, help="sampled SQLs")
    parser.add_argument("--per-sql", type=int, default=2, help="candidates tested per SQL")
    parser.add_argument("--seed", type=int, default=ROUNDTRIP_SEED)
    parser.add_argument("--input", default="data/training/verbalized.jsonl")
    parser.add_argument("--pool", default="data/training/pool.jsonl")
    parser.add_argument("--out", default="data/training/roundtrip_report.jsonl")
    add_profile_argument(parser)
    args = parser.parse_args(argv)

    import psycopg

    from t2sql.core.config import REPO_ROOT, Settings
    from t2sql.dialects import get_dialect
    from t2sql.generation.client import chat
    from t2sql.retrieval.dictionary import load_dictionary
    from t2sql.validation.executor import run_guarded
    from t2sql.validation.guard import guard_sql

    settings = Settings.from_env()
    active = load_active_profile(args.profile)
    profile = active.profile
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    guard_kwargs = {
        "dialect": dialect,
        "allowed_tables": set(dictionary.tables),
        "blocked_columns": dictionary.blocked_columns(),
    }
    sampled = sample_sqls(load_jsonl_tolerant(REPO_ROOT / args.input), args.n, args.seed)
    templates: dict[str, str] = {}
    for row in load_jsonl_tolerant(REPO_ROOT / args.pool):
        templates.setdefault(row["sql"], row["question"])

    report: list[dict[str, Any]] = []
    server_failures_in_a_row = 0
    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)

        def run_sql(sql: str):
            return run_guarded(conn, guard_sql(sql, **guard_kwargs).sql).rows

        def ask(messages):
            return chat(settings.llm_base_url, messages, max_tokens=512).text

        for n, row in enumerate(sampled, 1):
            gold_tables = sorted(row.get("tables") or [])
            gold_rows, gold_error = gold_result(row["sql"], run_sql)
            questions = [
                (c["question"], c["style"]) for c in pick_candidates(row, args.per_sql, args.seed)
            ]
            if row["sql"] in templates:
                questions.append((templates[row["sql"]], TEMPLATE_STYLE))
            for question, style in questions:
                case = Case(row["sql"], question, style, row["pattern"])
                messages = serving_messages(
                    question, gold_tables, row["sql"], schema, dictionary, active.ref_now
                )
                rec = evaluate_candidate(case, messages, ask, run_sql, gold_rows, gold_error)
                report.append(rec)
                if rec["reason"].startswith(SERVER_REASON_PREFIX):
                    server_failures_in_a_row += 1
                    if server_failures_in_a_row >= MAX_CONSECUTIVE_SERVER_ERRORS:
                        raise SystemExit("model server keeps failing; stopping, nothing written")
                else:
                    server_failures_in_a_row = 0
            print(f"[{n}/{len(sampled)}] {row['pattern']}: {len(questions)} questions", flush=True)

    out = REPO_ROOT / args.out
    with out.open("w", encoding="utf-8") as fh:
        for rec in report:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(json.dumps(summarize(report), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
