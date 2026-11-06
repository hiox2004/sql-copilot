"""Prompt budget and retrieval fallback in the pipeline. Fakes only: no DB, no model server."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.dialects import get_dialect
from t2sql.generation.client import Completion
from t2sql.generation.prompt import build_messages
from t2sql.graph import pipeline
from t2sql.graph.pipeline import PromptTooLarge, _fit_prompt, answer_question, estimate_tokens
from t2sql.retrieval import retrieve
from t2sql.retrieval.context import render_context
from t2sql.retrieval.dictionary import parse_dictionary

TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
DICTIONARY = parse_dictionary(
    """
meta:
  id: fake
  dialect: postgres
  version: 1
global_rules:
  - id: r1
    text: "Only SELECT."
tables:
  subscriptions:
    description: "Plan subscriptions."
    columns:
      status:
        description: "Subscription state."
  users:
    description: "People who log in."
    columns:
      email:
        pii: true
"""
)


def _table(name: str, *cols: str) -> TableInfo:
    return TableInfo(name, tuple(ColumnInfo(c, "text", False) for c in cols))


def _wide_schema(n: int) -> SchemaInfo:
    """n tables with no foreign keys; names tab00.. so the prompt shows which ones were kept."""
    return SchemaInfo(tuple(_table(f"tab{i:02d}", "id", "label") for i in range(n)))


def _reply(sql: str) -> Completion:
    return Completion(json.dumps({"sql": sql, "assumptions": []}), 0.0, 1, 1)


def _fake_verify_ok(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline, "verify_sql", lambda conn, sql, **kw: SimpleNamespace(ok=True, sql=sql, error="")
    )
    monkeypatch.setattr(
        pipeline, "run_guarded", lambda conn, sql: SimpleNamespace(columns=["n"], rows=[(1,)])
    )


def test_estimate_counts_chars_over_3_5_plus_reply():
    messages = [{"role": "system", "content": "x" * 35}, {"role": "user", "content": "y" * 35}]
    assert estimate_tokens(messages, 512) == 20 + 512


def test_fit_prompt_keeps_everything_when_it_fits():
    _, names, hints, shots = _fit_prompt(
        "subscriptions by status?",
        schema=_wide_schema(12),
        dictionary=DICTIONARY,
        today=TODAY,
        selected=None,
        value_hints=True,
        examples=None,
        context_tokens=10**6,
        reply_tokens=512,
    )
    assert (names, hints, shots) == (None, True, None)


def test_fit_prompt_drops_value_hints_before_tables():
    enum_status = ColumnInfo("status", "text", False, enum_values=("active", "canceled"))
    subs = TableInfo("subscriptions", (ColumnInfo("id", "integer", False), enum_status))
    schema = SchemaInfo((subs,) + _wide_schema(11).tables)

    def fit(context_tokens: int, value_hints: bool):
        return _fit_prompt(
            "subscriptions by status?",
            schema=schema,
            dictionary=DICTIONARY,
            today=TODAY,
            selected=None,
            value_hints=value_hints,
            examples=None,
            context_tokens=context_tokens,
            reply_tokens=512,
        )

    no_hints = fit(10**6, False)[0]
    limit = estimate_tokens(no_hints, 512)  # exactly the size without hints
    messages, names, hints, _ = fit(limit, True)
    assert hints is False
    assert names is None  # every table is still shown
    assert messages == no_hints


def test_fit_prompt_then_drops_lowest_ranked_tables():
    schema = _wide_schema(12)
    selected = [f"tab{i:02d}" for i in range(6)]  # seeds first, lowest-ranked last
    three = render_context(schema, DICTIONARY, TODAY, selected[:3])
    limit = estimate_tokens(build_messages("anything", three, TODAY), 0)
    messages, names, _, _ = _fit_prompt(
        "anything",
        schema=schema,
        dictionary=DICTIONARY,
        today=TODAY,
        selected=selected,
        value_hints=False,
        examples=None,
        context_tokens=limit,
        reply_tokens=0,
    )
    assert names == selected[:3]
    assert "tab00" in messages[1]["content"]
    assert "tab05" not in messages[1]["content"]


def test_prompt_that_cannot_fit_raises_prompt_too_large():
    with pytest.raises(PromptTooLarge) as info:
        _fit_prompt(
            "anything",
            schema=_wide_schema(12),
            dictionary=DICTIONARY,
            today=TODAY,
            selected=None,
            value_hints=False,
            examples=None,
            context_tokens=100,  # rules and metrics alone do not fit 100 tokens
            reply_tokens=512,
        )
    assert info.value.limit == 100


def test_tiny_context_is_refused_before_any_model_call():
    calls: list[int] = []
    with pytest.raises(PromptTooLarge):
        answer_question(
            "how many subscriptions?",
            conn=None,
            schema=_wide_schema(3),
            dictionary=DICTIONARY,
            dialect=get_dialect("postgres"),
            today=TODAY,
            ask=lambda m: calls.append(1) or _reply("SELECT 1"),
            context_tokens=300,
        )
    assert calls == []


def test_repair_retry_that_outgrows_context_is_refused_not_sent(monkeypatch):
    sent: list[int] = []

    def ask(messages):
        sent.append(len(messages))
        return _reply("SELECT nope FROM subscriptions")

    monkeypatch.setattr(
        pipeline,
        "verify_sql",
        lambda conn, sql, **kw: SimpleNamespace(ok=False, sql=sql, error="column nope missing"),
    )
    schema = _wide_schema(3)
    context = render_context(schema, DICTIONARY, TODAY)
    first = build_messages("how many subscriptions?", context, TODAY)
    with pytest.raises(PromptTooLarge):
        answer_question(
            "how many subscriptions?",
            conn=None,
            schema=schema,
            dictionary=DICTIONARY,
            dialect=get_dialect("postgres"),
            today=TODAY,
            ask=ask,
            prerepair=False,
            context_tokens=estimate_tokens(first, 512),  # first prompt fits exactly; retry does not
        )
    assert sent == [2]  # one call went out; the oversized retry was never sent


def test_retrieval_miss_shows_catalog_and_four_detailed_tables(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(retrieve, "select_tables", lambda q, s, d: [])
    _fake_verify_ok(monkeypatch)

    def ask(messages):
        seen.append(messages[1]["content"])
        return _reply("SELECT 1 AS n")

    answer = answer_question(
        "zebra",
        conn=None,
        schema=_wide_schema(36),
        dictionary=DICTIONARY,
        dialect=get_dialect("postgres"),
        today=TODAY,
        ask=ask,
    )
    prompt = seen[0]
    assert answer.fallback is True and answer.ok is True
    assert "## All tables (names only)" in prompt and "tab35" in prompt  # every name is known
    assert "TABLE tab03(" in prompt and "TABLE tab04(" not in prompt  # 4 detailed, no more


def test_fallback_set_is_at_most_four_tables_and_never_empty():
    picked = retrieve.fallback_tables("zebra", _wide_schema(36), DICTIONARY)
    assert picked == ["tab00", "tab01", "tab02", "tab03"]  # no FKs: core falls back to name order


def test_fallback_is_false_when_retrieval_matches(monkeypatch):
    monkeypatch.setattr(retrieve, "select_tables", lambda q, s, d: ["tab01"])
    _fake_verify_ok(monkeypatch)
    answer = answer_question(
        "tab01 rows",
        conn=None,
        schema=_wide_schema(12),
        dictionary=DICTIONARY,
        dialect=get_dialect("postgres"),
        today=TODAY,
        ask=lambda m: _reply("SELECT 1 AS n"),
    )
    assert answer.fallback is False
