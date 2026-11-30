"""Promote reviewed feedback into example-store rows. The only path from feedback to the store.

A record is accepted only if EVERY rule holds (checked in this order, first failure wins):
  1. a human approved it (`reviewed`, set by the CLI from the reviews file);
  2. it has SQL to learn from: 'up' uses its own sql, 'down' needs a corrected_sql;
  3. no e-mail address in the question or SQL, and no run of 7+ digits in the question;
  4. the SQL passes `guard_sql` (read-only, allowed tables, no PII columns, LIMIT added);
  5. the guarded SQL executes via the read-only runner and returns 1 to MAX_ROWS rows, not all NULL;
  6. the question is not a golden question, and the SQL is not 0.85+ similar to a golden SQL;
  7. the normalised question is not already in the store or earlier in this batch.

The comment is never copied into a row. Row format matches data/training/examples_b1.jsonl.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from t2sql.feedback.store import FeedbackRecord
from t2sql.generation.prompt import SYSTEM_PROMPT
from t2sql.validation.guard import guard_sql

MAX_ROWS = 100
SQL_SIMILARITY_LIMIT = 0.85
PINNED_TODAY = (
    "2026-11-05 12:00 UTC"  # same pin as REF_NOW in infra/postgres/init/02_load_schema.sh
)
PINNED_TODAY_SQL = "2026-11-05 12:00:00+00"
SOURCE_TAG = "feedback"
_QUESTION_MARK = "## Question\n"

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+[.][A-Za-z]{2,}")
_LONG_DIGITS = re.compile(r"[0-9]{7,}")
_WS = re.compile(r"\s+")

RunFn = Callable[[str], Sequence[Sequence[Any]]]
Rejection = tuple[FeedbackRecord, str]


def system_text() -> str:
    return SYSTEM_PROMPT.format(today=PINNED_TODAY, today_sql=PINNED_TODAY_SQL)


def norm_question(text: str) -> str:
    return _WS.sub(" ", text.strip().lower()).rstrip("?.! ")


def norm_sql(text: str) -> str:
    return _WS.sub(" ", text.strip().lower()).rstrip(";").strip()


def row_question(row: Mapping[str, Any]) -> str | None:
    """Question text from a chat-format example row, or None if the row is not one."""
    try:
        user = next(m["content"] for m in row["messages"] if m["role"] == "user")
    except (KeyError, StopIteration, TypeError):
        return None
    return user.rsplit(_QUESTION_MARK, 1)[-1].strip() if isinstance(user, str) else None


def to_example_row(record: FeedbackRecord, sql: str) -> dict[str, Any]:
    """One training row in the examples_b1 shape. The comment is deliberately absent."""
    return {
        "messages": [
            {"role": "system", "content": system_text()},
            {"role": "user", "content": "\n\n" + _QUESTION_MARK + record.question},
            {"role": "assistant", "content": json.dumps({"sql": sql, "assumptions": []})},
        ],
        "meta": {
            "source": SOURCE_TAG,
            "kind": "example_store",
            "feedback_id": record.id,
            "reviewed_at": record.reviewed_at,
        },
    }


def _candidate_sql(record: FeedbackRecord) -> str | None:
    if record.verdict == "up":
        return record.sql
    if record.verdict == "down":
        return record.corrected_sql
    return None


def _check_one(
    record: FeedbackRecord,
    *,
    dictionary: Any,
    dialect: Any,
    run: RunFn,
    golden: list[tuple[str, str]],
    seen_questions: set[str],
) -> tuple[str, str] | str:
    """Return (sql, normalised question) if accepted, or a reason string if refused."""
    if not record.reviewed:
        return "not approved by a human reviewer"
    sql = _candidate_sql(record)
    if record.verdict == "down" and not sql:
        return "down-vote without a corrected_sql"
    if not sql:
        return "no SQL to learn from"
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        return "no SQL to learn from"

    if _EMAIL.search(record.question) or _EMAIL.search(sql):
        return "contains an e-mail address"
    if _LONG_DIGITS.search(record.question):
        return "question contains a long digit sequence (possible identifier)"

    try:
        guarded = guard_sql(
            sql,
            dialect=dialect,
            allowed_tables=set(dictionary.tables),
            blocked_columns=dictionary.blocked_columns(),
            max_rows=MAX_ROWS,
        )
    except Exception as exc:  # any refusal or parse failure rejects the record
        rule = getattr(exc, "rule", type(exc).__name__)
        return f"guard refused ({rule})"

    try:
        rows = run(guarded.sql)
    except Exception as exc:
        return f"execution failed ({type(exc).__name__})"
    if not 1 <= len(rows) <= MAX_ROWS:
        return f"returned {len(rows)} rows; need 1 to {MAX_ROWS}"
    if all(value is None for row in rows for value in row):
        return "every value is NULL"

    nq = norm_question(record.question)
    ns = norm_sql(sql)
    for gq, gs in golden:
        if nq == gq:
            return "question equals a golden question"
        if difflib.SequenceMatcher(None, ns, gs, autojunk=False).ratio() >= SQL_SIMILARITY_LIMIT:
            return "SQL is too similar to a golden SQL"

    if nq in seen_questions:
        return "duplicate of an existing example question"
    return sql, nq


def promote(
    records: Iterable[FeedbackRecord],
    dictionary: Any,
    dialect: Any,
    run: RunFn,
    golden_items: Iterable[Any],
    existing_store_rows: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[Rejection]]:
    """Return (accepted example rows, [(record, reason), ...] for everything refused).

    `run(sql)` must execute an already-guarded SELECT read-only and return its rows (for the CLI
    that is `run_guarded(conn, sql).rows`). `golden_items` are objects with `.question` and `.sql`.
    """
    golden = [(norm_question(g.question), norm_sql(g.sql)) for g in golden_items]
    seen: set[str] = set()
    for row in existing_store_rows:
        q = row_question(row)
        if q is not None:
            seen.add(norm_question(q))

    accepted: list[dict[str, Any]] = []
    rejected: list[Rejection] = []
    for record in records:
        outcome = _check_one(
            record,
            dictionary=dictionary,
            dialect=dialect,
            run=run,
            golden=golden,
            seen_questions=seen,
        )
        if isinstance(outcome, str):
            rejected.append((record, outcome))
            continue
        sql, nq = outcome
        seen.add(nq)
        accepted.append(to_example_row(record, sql))
    return accepted, rejected
