"""The whole copilot for one question: context -> generate -> verify/repair -> guarded run.

This is the single entry point the API calls (and the benchmark can reuse). It knows nothing about
HTTP. The model call is injected as `ask` so tests can feed it attack SQL without a model.

Safety order is fixed: model SQL is never executed unless `verify_sql` (Guard + EXPLAIN) approved
it, and then only through `run_guarded` (read-only transaction, our own timeout).
"""

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg

from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import SchemaInfo
from t2sql.dialects.base import Dialect
from t2sql.generation.client import Completion
from t2sql.generation.prompt import build_messages
from t2sql.graph.repair import MAX_RETRIES, generate_with_repair
from t2sql.retrieval.context import render_context
from t2sql.retrieval.retrieve import RETRIEVAL_MIN_TABLES, select_tables
from t2sql.validation.executor import QueryTimeout, run_guarded
from t2sql.validation.prerepair import prerepair
from t2sql.validation.verify import repair_hint, tables_in_sql, verify_sql, widen_tables

MAX_ANSWER_ROWS = 200  # rows returned to the caller; the query itself is already LIMIT-capped


@dataclass
class Answer:
    ok: bool
    question: str
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    truncated: bool = False
    tables_used: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    attempts: int = 0
    prerepaired: bool = False  # the SQL was fixed by a deterministic rewrite, not a model retry
    seconds: float = 0.0
    error: str | None = None  # short, safe to show to the user


def repair_hinter(
    schema: SchemaInfo,
    *,
    sqlglot_dialect: str,
    blocked: Collection[tuple[str, str]],
    shown: Collection[str] | None,
) -> Callable[[str, str], str]:
    """Build the `hint` for the repair loop. `shown` is the tables the prompt showed (None when
    retrieval was not used, which keeps the hint unchanged). Each retry may add up to 3 tables
    that the error points at; the set grows across retries of one question."""
    seen = set(shown) if shown is not None else None

    def hint(error: str, sql: str) -> str:
        extra: list[str] = []
        if seen is not None:
            extra = widen_tables(error, schema, shown=seen, blocked_columns=blocked)
            seen.update(extra)
        return repair_hint(
            error,
            sql,
            schema,
            sqlglot_dialect=sqlglot_dialect,
            blocked_columns=blocked,
            extra_tables=extra,
        )

    return hint


@dataclass(frozen=True)
class _BlockedView:
    """The one Dictionary method prerepair needs, as the attribute it reads."""

    blocked_columns: frozenset[tuple[str, str]]


def prerepair_rewriter(
    schema: SchemaInfo, dictionary: Dictionary, dialect: Dialect
) -> Callable[[str, str], str | None]:
    """A `prerepair` hook for generate_with_repair: fixes one mistyped column, no model call."""
    view = _BlockedView(frozenset(dictionary.blocked_columns()))

    def rewrite(sql: str, error: str) -> str | None:
        result = prerepair(
            sql,
            error,
            schema,
            view,
            dialect.sqlglot_name,
            error_patterns=dialect.missing_column_patterns,
        )
        return result.sql

    return rewrite


def answer_question(
    question: str,
    *,
    conn: "psycopg.Connection",
    schema: SchemaInfo,
    dictionary: Dictionary,
    dialect: Dialect,
    today: datetime,
    ask: Callable[[list[dict[str, str]]], Completion],
    max_retries: int = MAX_RETRIES,
    value_hints: bool = False,
    prerepair: bool = True,
) -> Answer:
    selected = None
    if len(schema.tables) > RETRIEVAL_MIN_TABLES:
        selected = select_tables(question, schema, dictionary) or None  # no match: show all
    context = render_context(schema, dictionary, today, selected, value_hints=value_hints)
    blocked = dictionary.blocked_columns()
    # Retrieval may have hidden a table the SQL needs; see repair_hinter.
    hint = repair_hinter(
        schema, sqlglot_dialect=dialect.sqlglot_name, blocked=blocked, shown=selected
    )
    outcome = generate_with_repair(
        build_messages(question, context, today),
        ask=ask,
        verify=lambda sql: verify_sql(
            conn,
            sql,
            dialect=dialect,
            allowed_tables=set(dictionary.tables),
            blocked_columns=blocked,
        ),
        hint=hint,
        max_retries=max_retries,
        prerepair=prerepair_rewriter(schema, dictionary, dialect) if prerepair else None,
    )
    answer = Answer(
        ok=False,
        question=question,
        attempts=len(outcome.attempts),
        prerepaired=outcome.prerepaired,
        seconds=round(outcome.seconds, 2),
    )
    data = outcome.data or {}
    raw = data.get("assumptions")
    answer.assumptions = [str(a) for a in raw][:3] if isinstance(raw, list) else []
    if not outcome.ok or outcome.sql is None:
        last = outcome.attempts[-1].error if outcome.attempts else "no answer"
        answer.error = f"Could not produce a safe, valid query: {last}"
        return answer
    try:
        result = run_guarded(conn, outcome.sql)
    except QueryTimeout:
        answer.sql, answer.error = outcome.sql, "The query took too long and was cancelled."
        return answer
    except psycopg.Error as exc:
        conn.rollback()
        answer.sql = outcome.sql
        answer.error = f"The database rejected the query: {str(exc).strip().splitlines()[0][:150]}"
        return answer
    answer.ok, answer.sql = True, outcome.sql
    answer.tables_used = tables_in_sql(outcome.sql, dialect.sqlglot_name, dictionary.tables)[:8]
    answer.columns = list(result.columns)
    answer.rows = [list(r) for r in result.rows[:MAX_ANSWER_ROWS]]
    answer.truncated = len(result.rows) > MAX_ANSWER_ROWS
    return answer
