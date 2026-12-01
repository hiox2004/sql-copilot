"""The whole copilot for one question: context -> generate -> verify/repair -> guarded run.

This is the single entry point the API calls (and the benchmark can reuse). It knows nothing about
HTTP. The model call is injected as `ask` so tests can feed it attack SQL without a model.

Safety order is fixed: model SQL is never executed unless `verify_sql` (Guard + EXPLAIN) approved
it, and then only through `run_guarded` (read-only transaction, our own timeout).

Trust (optional, off by default): `trust_samples` asks the model again and compares the rows, and
`check_ambiguity` returns one clarifying question instead of writing SQL for a vague word. With the
defaults, the answer's SQL, rows and error are exactly what they were before these options existed.
"""

import math
import time
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg

from t2sql.core.config import TRUST_DEFAULT_TEMPERATURE, TRUST_MAX_SAMPLES
from t2sql.core.consistency import Answer as SampledAnswer
from t2sql.core.consistency import agreement
from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import SchemaInfo
from t2sql.core.trust import decide_state
from t2sql.dialects.base import Dialect
from t2sql.explain.explain import explain_sql
from t2sql.generation.client import (
    DEFAULT_MAX_TOKENS,
    Completion,
    no_sql_reply_reason,
    parse_model_json,
)
from t2sql.generation.prompt import build_messages
from t2sql.graph.repair import MAX_RETRIES, generate_with_repair
from t2sql.retrieval.ambiguity import detect_ambiguity
from t2sql.retrieval.context import render_context
from t2sql.retrieval.retrieve import RETRIEVAL_MIN_TABLES, select_tables_with_reason
from t2sql.validation.definition_check import check_definitions
from t2sql.validation.executor import QueryResult, QueryTimeout, run_guarded
from t2sql.validation.guard import GuardViolation, guard_sql
from t2sql.validation.placeholder import is_placeholder
from t2sql.validation.prerepair import prerepair
from t2sql.validation.sanity import check_result
from t2sql.validation.units_check import check_units
from t2sql.validation.verify import Verdict, repair_hint, tables_in_sql, verify_sql, widen_tables

MAX_ANSWER_ROWS = 200  # rows returned to the caller; the query itself is already LIMIT-capped
DEFAULT_CONTEXT_TOKENS = 4096  # matches the llama-server -c default (Settings.llm_context_tokens)
CHARS_PER_TOKEN = 3.5  # estimate; deliberately low so the estimate errs on the big side
# sample(messages, temperature) -> Completion. Production binds the trust temperature to chat().
SampleFn = Callable[[list[dict[str, str]], float], Completion]
UNANSWERED_REASON = "The model did not return a usable answer."
AMBIGUOUS_REASON = "The question has a vague word, so no query was written."


class PromptTooLarge(Exception):
    """The prompt cannot fit the model context even after shrinking. Maps to HTTP 413."""

    def __init__(self, estimated: int, limit: int) -> None:
        super().__init__(f"prompt needs about {estimated} tokens, context is {limit}")
        self.estimated = estimated
        self.limit = limit


def estimate_tokens(messages: Sequence[dict[str, str]], reply_tokens: int) -> int:
    """Conservative token estimate for the prompt plus the reserved reply."""
    chars = sum(len(m["content"]) for m in messages)
    return math.ceil(chars / CHARS_PER_TOKEN) + reply_tokens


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
    fallback: bool = False  # retrieval found no table; a capped fallback set was shown instead
    prerepaired: bool = False  # the SQL was fixed by a deterministic rewrite, not a model retry
    seconds: float = 0.0
    error: str | None = None  # short, safe to show to the user
    examples_used: int = 0  # few-shot examples shown in the prompt
    sample_seconds: float = 0.0  # time spent on the extra trust samples (their own step)
    trust_state: str = "none"  # 'confident', 'check' or 'none' (see t2sql.core.trust)
    trust_reasons: list[str] = field(default_factory=list)
    agreement: float | None = None  # share of answers whose rows match the greedy rows
    clarification: str | None = None  # one question to ask before any query is written
    refused: bool = False  # v4 contract: the model refused; no SQL was verified or run
    reason: str | None = None  # the model's short reason for the refusal (refused only)
    explanation: list[str] = field(default_factory=list)  # plain-English steps of the final SQL


class RefusalReply(Exception):
    """Raised inside the ask step when the model refuses (v4). It stops the repair loop."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


REFUSAL_REASON_MAX = 200  # matches the "reason" maxLength in REFUSAL_OUTPUT_SCHEMA
GENERIC_REFUSAL_REASON = "I could not write a query for this question."
PLACEHOLDER_REASON = (
    "the data needed for this question is not in the database (placeholder query)"
)


class PlaceholderSQL(Exception):
    """The model wrote a stand-in query (SELECT NULL and similar). Raised before the Guard."""

    def __init__(self, sql: str) -> None:
        super().__init__("placeholder query")
        self.sql = sql


def refusal_aware(ask: Callable[[list[dict[str, str]]], Completion]) -> Callable[..., Completion]:
    """Wrap `ask` so a refusal reply raises RefusalReply before any parse, verify or repair.

    The repair loop (graph/repair.py) only sees replies that are not refusals, so a refusal never
    reaches EXPLAIN, the Guard or the retry message. Non-refusal replies pass through unchanged.
    """

    def checked(history: list[dict[str, str]]) -> Completion:
        reply = ask(history)
        # No SQL at all (empty, blank, null or comment-only) is a refusal, whatever the text.
        found = no_sql_reply_reason(reply.text)
        if found is not None:
            raise RefusalReply((found or GENERIC_REFUSAL_REASON)[:REFUSAL_REASON_MAX])
        return reply

    return checked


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
    examples: Sequence[Any] | None = None,
    example_selector: Callable[[str, Sequence[str]], Sequence[Any]] | None = None,
    context_tokens: int = DEFAULT_CONTEXT_TOKENS,
    reply_tokens: int = DEFAULT_MAX_TOKENS,
    trust_samples: int = 0,
    trust_temperature: float = TRUST_DEFAULT_TEMPERATURE,
    sample: SampleFn | None = None,
    check_ambiguity: bool = False,
    refusal_contract: bool = False,
    final_messages: list[dict[str, str]] | None = None,
) -> Answer:
    """Answer one question. The defaults keep the original behaviour: no extra model calls and
    no clarification. `trust_samples` (0 to 4) asks the model that many more times at
    `trust_temperature` through `sample`, and compares the rows. `check_ambiguity` returns a
    clarifying question, with no model call, for a vague word the dictionary does not define.
    `refusal_contract=True` (opt-in, prompt v4) lets the model refuse: the answer then has
    `refused=True`, `reason`, no SQL, and nothing is verified or run.
    `final_messages`, when given, is filled with the exact messages of the model call that
    produced the answer's SQL (after any repair turns), so a caller's trust samples can reuse
    them. It stays empty when no SQL was produced."""
    if isinstance(trust_samples, bool) or not isinstance(trust_samples, int):
        raise ValueError("trust_samples must be an integer")
    if not 0 <= trust_samples <= TRUST_MAX_SAMPLES:
        raise ValueError(f"trust_samples must be in [0, {TRUST_MAX_SAMPLES}]")
    if trust_samples and sample is None:
        raise ValueError("trust_samples needs a sample callable")
    if check_ambiguity:
        clarify = detect_ambiguity(question, dictionary)
        if clarify is not None:
            return Answer(
                ok=False,
                question=question,
                clarification=clarify,
                trust_reasons=[AMBIGUOUS_REASON],
            )
    fallback = False
    selected: list[str] | None = None  # None = every table (only for small schemas)
    if len(schema.tables) > RETRIEVAL_MIN_TABLES:
        selected, fallback = select_tables_with_reason(question, schema, dictionary)
    if example_selector is not None:
        # Examples are chosen from the SAME tables the prompt is built from (after retrieval).
        examples = example_selector(question, selected or [])
    messages, selected, value_hints, examples = _fit_prompt(
        question,
        schema=schema,
        dictionary=dictionary,
        today=today,
        selected=selected,
        value_hints=value_hints,
        examples=examples,
        context_tokens=context_tokens,
        reply_tokens=reply_tokens,
        catalog=fallback,
        refusal_contract=refusal_contract,
    )
    blocked = dictionary.blocked_columns()
    # Retrieval may have hidden a table the SQL needs; see repair_hinter.
    hint = repair_hinter(
        schema, sqlglot_dialect=dialect.sqlglot_name, blocked=blocked, shown=selected
    )

    def budgeted_ask(history: list[dict[str, str]]) -> Completion:
        # Repair retries grow the prompt; re-check before every model call.
        estimated = estimate_tokens(history, reply_tokens)
        if estimated > context_tokens:
            raise PromptTooLarge(estimated, context_tokens)
        return ask(history)

    def checked_verify(sql: str) -> Verdict:
        # Contract on: a stand-in query is refused before the Guard or EXPLAIN ever see it.
        if refusal_contract:
            placeholder, _why = is_placeholder(sql, dialect.sqlglot_name)
            if placeholder:
                raise PlaceholderSQL(sql)
        return verify_sql(
            conn,
            sql,
            dialect=dialect,
            allowed_tables=set(dictionary.tables),
            blocked_columns=blocked,
        )

    started = time.perf_counter()
    try:
        outcome = generate_with_repair(
            messages,
            ask=refusal_aware(budgeted_ask) if refusal_contract else budgeted_ask,
            verify=checked_verify,
            hint=hint,
            max_retries=max_retries,
            prerepair=prerepair_rewriter(schema, dictionary, dialect) if prerepair else None,
        )
    except (RefusalReply, PlaceholderSQL) as stop:
        # A refusal is a state, not an error: no SQL to show, nothing verified or run.
        reason = stop.reason if isinstance(stop, RefusalReply) else PLACEHOLDER_REASON
        return Answer(
            ok=False,
            question=question,
            fallback=fallback,
            seconds=round(time.perf_counter() - started, 2),
            examples_used=len(examples or []),
            refused=True,
            reason=reason,
        )
    answer = Answer(
        ok=False,
        question=question,
        attempts=len(outcome.attempts),
        prerepaired=outcome.prerepaired,
        fallback=fallback,
        seconds=round(outcome.seconds, 2),
        examples_used=len(examples or []),
    )
    data = outcome.data or {}
    raw = data.get("assumptions")
    answer.assumptions = [str(a) for a in raw][:3] if isinstance(raw, list) else []
    if not outcome.ok or outcome.sql is None:
        last = outcome.attempts[-1].error if outcome.attempts else "no answer"
        answer.error = f"Could not produce a safe, valid query: {last}"
        return _unanswered(answer)
    if final_messages is not None:
        final_messages[:] = outcome.messages
    try:
        result = run_guarded(conn, outcome.sql)
    except QueryTimeout:
        answer.sql, answer.error = outcome.sql, "The query took too long and was cancelled."
        return _unanswered(answer)
    except psycopg.Error as exc:
        conn.rollback()
        answer.sql = outcome.sql
        answer.error = f"The database rejected the query: {str(exc).strip().splitlines()[0][:150]}"
        return _unanswered(answer)
    answer.ok, answer.sql = True, outcome.sql
    answer.tables_used = tables_in_sql(outcome.sql, dialect.sqlglot_name, dictionary.tables)[:8]
    answer.columns = list(result.columns)
    answer.rows = [list(r) for r in result.rows[:MAX_ANSWER_ROWS]]
    answer.truncated = len(result.rows) > MAX_ANSWER_ROWS
    answer.explanation = _explain_for_answer(outcome.sql, dialect, dictionary)
    _judge_trust(
        answer,
        result=result,
        question=question,
        conn=conn,
        dialect=dialect,
        dictionary=dictionary,
        messages=outcome.messages,  # the prompt of the call that made the SQL, not the first one
        sample=sample,
        trust_samples=trust_samples,
        trust_temperature=trust_temperature,
    )
    return answer


def _explain_for_answer(sql: str, dialect: Dialect, dictionary: Dictionary) -> list[str]:
    """The 'What this query does' lines for an executed answer. Never raises: a failure is an
    empty list, so the explainer can never break an answer."""
    try:
        return list(explain_sql(sql, dialect.name, dictionary))
    except Exception:  # noqa: BLE001 - a display extra must not turn a good answer into an error
        return []


def _unanswered(answer: Answer) -> Answer:
    verdict = decide_state(None, [], answered=False)
    answer.trust_state = verdict.state
    answer.trust_reasons = list(verdict.reasons) or [UNANSWERED_REASON]
    return answer


def _judge_trust(
    answer: Answer,
    *,
    result: QueryResult,
    question: str,
    conn: "psycopg.Connection",
    dialect: Dialect,
    dictionary: Dictionary,
    messages: list[dict[str, str]],
    sample: SampleFn | None,
    trust_samples: int,
    trust_temperature: float,
) -> None:
    """Set the trust fields of an executed greedy answer: sampled agreement (optional), flags."""
    agree: float | None = None
    if trust_samples > 0 and sample is not None:
        started = time.perf_counter()
        completions = _draw_samples(messages, sample, trust_samples, trust_temperature)
        drawn = [
            _run_sample(conn, completion, dialect=dialect, dictionary=dictionary)
            for completion in completions
        ]
        answer.sample_seconds = round(time.perf_counter() - started, 2)
        greedy = SampledAnswer(rows=tuple(tuple(r) for r in result.rows))
        agree = agreement(greedy, drawn)
    columns, rows = list(result.columns), list(result.rows)
    sql = answer.sql or ""
    flags = [
        *check_units(sql, columns, rows, question, sqlglot_dialect=dialect.sqlglot_name),
        *check_definitions(question, sql, sqlglot_dialect=dialect.sqlglot_name),
        *check_result(question, columns, rows),
    ]
    # `agree` is passed as is: 0.0 is a real measurement, not "not measured".
    verdict = decide_state(agree, flags, answered=True)
    answer.trust_state = verdict.state
    answer.trust_reasons = list(verdict.reasons)
    answer.agreement = agree


def _draw_samples(
    messages: list[dict[str, str]], sample: SampleFn, count: int, temperature: float
) -> list[Completion | None]:
    """Ask the model `count` more times at once (the server has 4 slots). A failed call is None.

    Only the model calls run in threads. Database work stays on the caller's thread, because a
    psycopg connection must not be shared between threads.
    """
    with ThreadPoolExecutor(max_workers=min(count, TRUST_MAX_SAMPLES)) as pool:
        futures = [pool.submit(sample, list(messages), temperature) for _ in range(count)]
        out: list[Completion | None] = []
        for future in futures:
            try:
                out.append(future.result())
            except Exception:  # noqa: BLE001  # one failed sample only counts as a disagreement
                out.append(None)
    return out


def _run_sample(
    conn: "psycopg.Connection",
    completion: Completion | None,
    *,
    dialect: Dialect,
    dictionary: Dictionary,
) -> SampledAnswer:
    """Guard and run one sampled answer. Any failure gives rows=None, which never matches."""
    if completion is None:
        return SampledAnswer(rows=None)
    data = parse_model_json(completion.text)
    if data is None:
        return SampledAnswer(rows=None)
    try:
        guarded = guard_sql(
            data["sql"],
            dialect=dialect,
            allowed_tables=set(dictionary.tables),
            blocked_columns=dictionary.blocked_columns(),
        )
        result = run_guarded(conn, guarded.sql)
    except (GuardViolation, QueryTimeout):
        return SampledAnswer(rows=None)
    except psycopg.Error:
        conn.rollback()
        return SampledAnswer(rows=None)
    return SampledAnswer(rows=tuple(tuple(r) for r in result.rows))


def _fit_prompt(
    question: str,
    *,
    schema: SchemaInfo,
    dictionary: Dictionary,
    today: datetime,
    selected: list[str] | None,
    value_hints: bool,
    examples: Sequence[Any] | None,
    context_tokens: int,
    reply_tokens: int,
    catalog: bool = False,
    refusal_contract: bool = False,
) -> tuple[list[dict[str, str]], list[str] | None, bool, Sequence[Any] | None]:
    """Build the prompt, shrinking it in steps until it fits `context_tokens` (prompt plus reply).

    Order: drop value hints, then drop examples, then drop the lowest-ranked tables (FK
    neighbours first, since select_tables puts seeds first). Raises PromptTooLarge if still too big.
    """

    def build(names: list[str] | None, hints: bool, shots: Sequence[Any] | None):
        context = render_context(
            schema, dictionary, today, names, value_hints=hints, catalog=catalog
        )
        return build_messages(
            question, context, today, examples=shots, refusal_contract=refusal_contract
        )

    names, hints, shots = selected, value_hints, examples
    messages = build(names, hints, shots)
    while estimate_tokens(messages, reply_tokens) > context_tokens:
        if hints:
            hints = False
        elif shots:
            shots = None
        else:
            current = names if names is not None else [t.name for t in schema.tables]
            if not current:
                raise PromptTooLarge(estimate_tokens(messages, reply_tokens), context_tokens)
            names = current[:-1]
        messages = build(names, hints, shots)
    return messages, names, hints, shots
