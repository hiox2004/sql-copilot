"""The second step of the trust check: what `POST /trust/{answer_id}` runs for one answer.

`/ask` answers greedily and leaves the trust state at 'checking'. This module does the rest:

  1. flags of the greedy answer (sanity, units, definitions): no model, no database;
  2. agreement: the model is asked `count` more times with the SAME prompt the greedy answer used,
     each sample is guarded and run, and the rows are compared with the greedy rows;
  3. the final state comes from `decide_state`, the same rule the one-step path used.

Model calls and database calls only happen in `trust_for_answer`, which the API runs while it holds
the Copilot lock. The flag helpers are pure. Nothing here knows about HTTP.
"""

import time
from collections.abc import Sequence
from typing import Any

import psycopg

from t2sql.core.consistency import Answer as SampledAnswer
from t2sql.core.consistency import agreement
from t2sql.core.dictionary_models import Dictionary
from t2sql.core.trust import decide_state
from t2sql.dialects.base import Dialect
from t2sql.graph.pipeline import SampleFn, _draw_samples, _run_sample
from t2sql.validation.definition_check import check_definitions
from t2sql.validation.executor import QueryTimeout, run_guarded
from t2sql.validation.sanity import check_result
from t2sql.validation.units_check import check_units

CHECKING_REASON = "The agreement check is running."
CANNOT_RUN_REASON = "The agreement check could not be run, so this answer is not confident."
# decide_state adds this line when agreement is None; the checking view drops it.
_NOT_MEASURED = "Agreement was not measured, so this answer is not confident."


def answer_flags(
    question: str, sql: str, columns: Sequence[str], rows: Sequence[Sequence[Any]], dialect: Dialect
) -> list:
    """The flags of one executed answer. Same three checks the one-step path runs."""
    cols, data = list(columns), [list(r) for r in rows]
    return [
        *check_units(sql, cols, data, question, sqlglot_dialect=dialect.sqlglot_name),
        *check_definitions(question, sql, sqlglot_dialect=dialect.sqlglot_name),
        *check_result(question, cols, data),
    ]


def checking_reasons(flags: Sequence) -> list[str]:
    """Reasons shown while the agreement check runs: the flags only, never 'not measured'."""
    verdict = decide_state(None, flags, answered=True)
    return [r for r in verdict.reasons if r != _NOT_MEASURED]


def run_agreement(
    conn: "psycopg.Connection",
    *,
    messages: list[dict[str, str]],
    greedy_rows: tuple[tuple[Any, ...], ...],
    sample: SampleFn,
    count: int,
    temperature: float,
    dialect: Dialect,
    dictionary: Dictionary,
) -> float:
    """Share of answers (greedy plus `count` samples) whose rows match the greedy rows."""
    completions = _draw_samples(messages, sample, count, temperature)
    drawn = [
        _run_sample(conn, completion, dialect=dialect, dictionary=dictionary)
        for completion in completions
    ]
    return agreement(SampledAnswer(rows=greedy_rows), drawn)


def trust_for_answer(
    conn: "psycopg.Connection",
    *,
    question: str,
    sql: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    truncated: bool,
    flags: Sequence,
    messages: list[dict[str, str]],
    sample: SampleFn,
    count: int,
    temperature: float,
    dialect: Dialect,
    dictionary: Dictionary,
) -> dict[str, Any]:
    """Final trust block for one answer: {state, reasons, agreement, sample_seconds}.

    The API keeps only 200 rows per answer. When the answer was cut there, the greedy SQL is run
    again for the full rows, so the comparison is not against a partial result. A database error
    other than a dropped connection gives 'check' with no agreement (never 'confident').
    """
    started = time.perf_counter()
    if truncated:
        try:
            full_rows = run_guarded(conn, sql).rows
        except psycopg.OperationalError:
            raise  # the caller reconnects once and tries again
        except (QueryTimeout, psycopg.Error):
            conn.rollback()
            return _cannot_run(flags, started)
        rows = [list(r) for r in full_rows]
        flags = answer_flags(question, sql, columns, rows, dialect)
    greedy_rows = tuple(tuple(r) for r in rows)
    agree = run_agreement(
        conn,
        messages=messages,
        greedy_rows=greedy_rows,
        sample=sample,
        count=count,
        temperature=temperature,
        dialect=dialect,
        dictionary=dictionary,
    )
    verdict = decide_state(agree, flags, answered=True)
    return {
        "state": verdict.state,
        "reasons": list(verdict.reasons),
        "agreement": agree,
        "sample_seconds": round(time.perf_counter() - started, 2),
    }


def _cannot_run(flags: Sequence, started: float) -> dict[str, Any]:
    reasons = [*checking_reasons(flags), CANNOT_RUN_REASON]
    return {
        "state": "check",
        "reasons": reasons,
        "agreement": None,
        "sample_seconds": round(time.perf_counter() - started, 2),
    }
