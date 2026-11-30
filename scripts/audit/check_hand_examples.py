"""Check a hand-written few-shot example file (chat JSONL, same row format as examples_b1.jsonl).

Usage:  python scripts/audit/check_hand_examples.py data/training/hand/definitions.jsonl

Per row: format (roles, question header, JSON reply with sql + assumptions, meta keys), Guard,
two executions (same rows, row count 1..100, not all NULL), duplicates within the file, and
collisions with the golden set (question equal after normalising, or SQL difflib ratio > 0.85).
Exit code is non-zero if any row fails. Failing rows are listed so they can be dropped.
"""

import difflib
import json
import re
import sys
from pathlib import Path

import psycopg

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.profile import load_profile
from t2sql.core.result_compare import results_match
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.executor import run_guarded
from t2sql.validation.golden import load_all_golden
from t2sql.validation.guard import GuardViolation, guard_sql

MAX_ROWS = 100
SQL_SIMILARITY_LIMIT = 0.85
META_KEYS = {"pattern": str, "template": str, "tables": list, "source": str, "kind": str}
QUESTION_HEADER = "\n\n## Question\n"
_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]")


def _norm_q(text: str) -> str:
    return _WS.sub(" ", _PUNCT.sub(" ", text.lower())).strip()


def _norm_sql(text: str) -> str:
    return _WS.sub(" ", text.strip().lower()).rstrip(";").strip()


def _format_problem(row: dict) -> str | None:
    if set(row) != {"messages", "meta"}:
        return f"top-level keys must be messages+meta, got {sorted(row)}"
    msgs = row["messages"]
    if [m.get("role") for m in msgs] != ["system", "user", "assistant"]:
        return "messages must be system, user, assistant"
    user = msgs[1]["content"]
    if QUESTION_HEADER not in user:
        return "user content lacks the '## Question' header"
    question = user.rsplit(QUESTION_HEADER, 1)[-1].strip()
    if not (8 <= len(question) <= 400) or "\n\n" in question:
        return "question must be 1 to 3 short sentences"
    try:
        reply = json.loads(msgs[2]["content"])
    except json.JSONDecodeError:
        return "assistant reply is not JSON"
    if set(reply) != {"sql", "assumptions"} or not isinstance(reply["assumptions"], list):
        return "reply must have exactly sql and assumptions (list)"
    if not isinstance(reply["sql"], str) or reply["sql"].rstrip().endswith(";"):
        return "sql must be a string without a trailing semicolon"
    meta = row["meta"]
    for key, typ in META_KEYS.items():
        if not isinstance(meta.get(key), typ):
            return f"meta.{key} missing or wrong type"
    if set(meta) != set(META_KEYS):
        return f"meta keys must be {sorted(META_KEYS)}"
    return None


def main(path: str) -> int:
    file = Path(path)
    lines = [ln for ln in file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    rows = [json.loads(ln) for ln in lines]

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    guard_kwargs = {
        "dialect": get_dialect(profile.dialect),
        "allowed_tables": set(dictionary.tables),
        "blocked_columns": dictionary.blocked_columns(),
    }
    golden = load_all_golden(REPO_ROOT / "data" / "eval" / "golden")
    golden_q = {_norm_q(g.question) for g in golden}
    golden_sql = [(g.id, _norm_sql(g.sql)) for g in golden]

    seen_q: set[str] = set()
    seen_sql: set[str] = set()
    failures = 0
    with psycopg.connect(Settings.from_env().ro_dsn) as conn:
        for i, row in enumerate(rows, 1):
            problem = _format_problem(row)
            question = (
                row["messages"][1]["content"].rsplit(QUESTION_HEADER, 1)[-1].strip()
                if not problem
                else ""
            )
            sql = json.loads(row["messages"][2]["content"])["sql"] if not problem else ""
            if not problem:
                nq, ns = _norm_q(question), _norm_sql(sql)
                if nq in seen_q or ns in seen_sql:
                    problem = "duplicate question or SQL within this file"
                elif nq in golden_q:
                    problem = "question equals a golden question"
                else:
                    hit = next(
                        (
                            gid
                            for gid, gs in golden_sql
                            if difflib.SequenceMatcher(None, ns, gs).ratio() > SQL_SIMILARITY_LIMIT
                        ),
                        None,
                    )
                    if hit:
                        problem = f"SQL too similar to golden item {hit}"
            if not problem:
                try:
                    guarded = guard_sql(sql, **guard_kwargs)
                except GuardViolation as exc:
                    problem = f"guard refused: {exc}"
            if not problem:
                try:
                    first = run_guarded(conn, guarded.sql)
                    second = run_guarded(conn, guarded.sql)
                except psycopg.Error as exc:
                    problem = f"database error: {str(exc).strip()[:200]}"
            if not problem:
                if not results_match(first.rows, second.rows, order_matters=False):
                    problem = "not deterministic across two runs"
                elif not 1 <= len(first.rows) <= MAX_ROWS:
                    problem = f"row count {len(first.rows)} outside 1..{MAX_ROWS}"
                elif all(v is None for r in first.rows for v in r):
                    problem = "all values NULL"
            if problem:
                failures += 1
                print(f"  FAIL line {i}: {problem}\n       q: {question[:110]}")
            else:
                seen_q.add(nq)
                seen_sql.add(ns)
                preview = str(first.rows[0])[:70]
                print(f"  OK   line {i}: {len(first.rows)} row(s); first: {preview}")
    print(f"\n{len(rows) - failures}/{len(rows)} rows OK, {failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
