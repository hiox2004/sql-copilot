"""The pipeline reports the exact prompt of the model call that made the SQL (no DB, no model).

With a repair turn the final call sees the history (bad reply plus repair message), so the trust
samples and `final_messages` must use that history, not the first prompt.
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.core.profile import load_profile
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.dialects import get_dialect
from t2sql.generation.client import Completion
from t2sql.graph import pipeline
from t2sql.graph.pipeline import answer_question
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.verify import Verdict

TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
PROFILE = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
DIALECT = get_dialect(PROFILE.dialect)
DICTIONARY = load_dictionary(REPO_ROOT / PROFILE.dictionary)
SCHEMA = SchemaInfo((TableInfo("organizations", (ColumnInfo("id", "integer", False),)),))
BAD = "SELECT wrong FROM organizations"
GOOD = "SELECT count(*) FROM organizations"
CONN = SimpleNamespace(rollback=lambda: None)


def reply(sql: str) -> Completion:
    body = json.dumps({"sql": sql, "tables_used": [], "assumptions": []})
    return Completion(text=body, seconds=0.1, prompt_tokens=1, completion_tokens=1)


def make_ask(*sqls):
    """A fake model: one reply per call, in order. `ask.calls` keeps the messages of each call."""
    replies = iter(sqls)

    def ask(messages):
        ask.calls.append([dict(m) for m in messages])
        return reply(next(replies))

    ask.calls = []
    return ask


@pytest.fixture
def db(monkeypatch):
    """Verify rejects BAD (so the repair loop runs) and accepts everything else."""

    def verify(conn, sql, **kwargs):
        if sql == BAD:
            return Verdict(False, sql, "column wrong does not exist")
        return Verdict(True, sql)

    monkeypatch.setattr(pipeline, "verify_sql", verify)
    monkeypatch.setattr(
        pipeline,
        "run_guarded",
        lambda conn, sql: SimpleNamespace(columns=["n"], rows=((150,),)),
    )


def ask_once(question, **kwargs):
    return answer_question(
        question,
        conn=CONN,
        schema=SCHEMA,
        dictionary=DICTIONARY,
        dialect=DIALECT,
        today=TODAY,
        **kwargs,
    )


def test_final_messages_are_the_repair_turn_call(db):
    ask = make_ask(BAD, GOOD)
    final: list[dict[str, str]] = []
    answer = ask_once("How many customers are there?", ask=ask, final_messages=final)
    assert answer.ok is True
    assert answer.attempts == 2
    assert len(ask.calls) == 2
    assert final == ask.calls[1]  # the call that made GOOD, with the repair turn in it
    assert final != ask.calls[0]
    assert any(m["role"] == "assistant" and BAD in m["content"] for m in final)


def test_trust_samples_reuse_the_repair_turn_prompt(db):
    ask = make_ask(BAD, GOOD)
    seen: list[list[dict[str, str]]] = []

    def sample(messages, temperature):
        seen.append(messages)
        return reply(GOOD)

    answer = ask_once(
        "How many customers are there?", ask=ask, trust_samples=2, sample=sample
    )
    assert answer.ok is True
    assert len(seen) == 2
    for messages in seen:
        assert messages == ask.calls[1]
        assert messages != ask.calls[0]
    assert answer.agreement == 1.0


def test_without_repair_final_messages_are_the_first_prompt(db):
    ask = make_ask(GOOD)
    final: list[dict[str, str]] = []
    answer = ask_once("How many customers are there?", ask=ask, final_messages=final)
    assert answer.ok is True and answer.attempts == 1
    assert final == ask.calls[0]


def test_final_messages_stay_empty_when_no_sql_is_produced(db):
    ask = make_ask(BAD, BAD, BAD)
    final: list[dict[str, str]] = []
    answer = ask_once("How many customers are there?", ask=ask, final_messages=final)
    assert answer.ok is False
    assert final == []
