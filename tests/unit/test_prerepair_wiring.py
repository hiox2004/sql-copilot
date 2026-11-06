"""Pre-repair wiring: a deterministic column rename runs before a model retry, with fakes only."""

import json
from types import SimpleNamespace

from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.dialects.postgres import PostgresDialect
from t2sql.generation.client import Completion
from t2sql.graph.pipeline import prerepair_rewriter
from t2sql.graph.repair import generate_with_repair
from t2sql.validation.prerepair import extract_bad_identifier
from t2sql.validation.verify import Verdict, verify_sql

DIALECT = PostgresDialect()
SCHEMA = SchemaInfo(
    (
        TableInfo(
            "orders",
            tuple(ColumnInfo(c, "text", False) for c in ("id", "customer_id", "amount_cents")),
        ),
    )
)
DICTIONARY = SimpleNamespace(blocked_columns=lambda: frozenset())
MISSING = 'column "amount_cent" does not exist'


def reply(sql):
    text = json.dumps({"sql": sql, "tables_used": ["orders"], "assumptions": []})
    return Completion(text, 1.0, 1, 1)


def scripted_ask(replies):
    calls = []

    def ask(messages):
        calls.append(messages)
        return replies.pop(0)

    return ask, calls


def hint(error, sql):
    return ""


def test_postgres_patterns_extract_the_bad_identifier():
    patterns = DIALECT.missing_column_patterns
    assert extract_bad_identifier('column "org_id" does not exist', patterns) == "org_id"
    assert extract_bad_identifier("column users.org_id does not exist", patterns) == "org_id"
    assert extract_bad_identifier('relation "orders" does not exist', patterns) is None


def test_prerepair_success_saves_the_model_call():
    ask, calls = scripted_ask([reply("SELECT amount_cent FROM orders")])

    def verify(sql):
        if "amount_cents" in sql:
            return Verdict(True, sql + " LIMIT 100")
        return Verdict(False, sql, MISSING)

    result = generate_with_repair(
        [{"role": "user", "content": "q"}],
        ask=ask,
        verify=verify,
        hint=hint,
        max_retries=2,
        prerepair=prerepair_rewriter(SCHEMA, DICTIONARY, DIALECT),
    )
    assert len(calls) == 1  # the fake model was asked exactly once
    assert result.ok and result.prerepaired
    assert result.sql == "SELECT amount_cents FROM orders LIMIT 100"
    assert len(result.attempts) == 1 and result.attempts[0].error == MISSING


def test_prerepair_none_falls_through_to_the_model_retry():
    ask, calls = scripted_ask(
        [reply("SELECT amount_cent FROM orders"), reply("SELECT amount_cents FROM orders")]
    )

    def verify(sql):
        if "amount_cents" in sql:
            return Verdict(True, sql)
        return Verdict(False, sql, MISSING)

    result = generate_with_repair(
        [{"role": "user", "content": "q"}],
        ask=ask,
        verify=verify,
        hint=hint,
        max_retries=2,
        prerepair=lambda sql, error: None,
    )
    assert len(calls) == 2  # the model retry ran, unchanged
    assert result.ok and not result.prerepaired
    assert len(result.attempts) == 2


def test_rewrite_that_fails_the_guard_is_discarded():
    ask, calls = scripted_ask(
        [reply("SELECT amount_cent FROM orders"), reply("SELECT id FROM orders")]
    )
    checked = []

    def verify(sql):
        if sql.startswith("DROP"):
            # Real Guard path. It refuses before any database connection is used (conn=None).
            verdict = verify_sql(None, sql, dialect=DIALECT, allowed_tables={"orders"})
            checked.append(verdict)
            return verdict
        if "amount_cent " in sql:
            return Verdict(False, sql, MISSING)
        return Verdict(True, sql)

    result = generate_with_repair(
        [{"role": "user", "content": "q"}],
        ask=ask,
        verify=verify,
        hint=hint,
        max_retries=2,
        prerepair=lambda sql, error: "DROP TABLE orders",
    )
    assert checked and not checked[0].ok  # the Guard refused the rewrite
    assert len(calls) == 2  # fell through to the model retry
    assert result.ok and not result.prerepaired
    assert result.sql == "SELECT id FROM orders"


def _run_answer(monkeypatch, *, prerepair_flag):
    """answer_question with fakes; returns whether the repair loop received a prerepair hook."""
    dictionary = SimpleNamespace(
        blocked_columns=lambda: frozenset(), global_rules=(), metrics={}, tables={}
    )
    from datetime import UTC, datetime

    from t2sql.graph import pipeline

    seen = {}
    real = pipeline.generate_with_repair

    def spy(messages, **kwargs):
        seen["prerepair"] = kwargs.get("prerepair")
        return real(messages, **kwargs)

    monkeypatch.setattr(pipeline, "generate_with_repair", spy)
    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(True, sql, ""))
    monkeypatch.setattr(
        pipeline, "run_guarded", lambda conn, sql: SimpleNamespace(columns=["x"], rows=[(1,)])
    )
    kwargs = {} if prerepair_flag is None else {"prerepair": prerepair_flag}
    pipeline.answer_question(
        "How many orders?",
        conn=object(),
        schema=SCHEMA,
        dictionary=dictionary,
        dialect=DIALECT,
        today=datetime(2026, 11, 5, 12, tzinfo=UTC),
        ask=lambda msgs: reply("SELECT 1"),
        max_retries=0,
        **kwargs,
    )
    return seen["prerepair"] is not None


def test_answer_question_prerepair_defaults_on(monkeypatch):
    assert _run_answer(monkeypatch, prerepair_flag=None) is True


def test_answer_question_prerepair_can_be_turned_off(monkeypatch):
    assert _run_answer(monkeypatch, prerepair_flag=False) is False
