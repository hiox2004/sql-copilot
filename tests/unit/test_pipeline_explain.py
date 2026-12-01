"""The explanation on an answer: filled for an executed query, empty for refusals and failures.

No model server, no database: the model is a fake `ask`, the Guard is real, the run is faked.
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
COUNT_ALL = "SELECT count(*) FROM organizations"
CONN = SimpleNamespace(rollback=lambda: None)


def reply(sql: str | None = None, text: str | None = None) -> Completion:
    body = text if text is not None else json.dumps(
        {"sql": sql, "tables_used": [], "assumptions": []}
    )
    return Completion(text=body, seconds=0.1, prompt_tokens=1, completion_tokens=1)


@pytest.fixture
def fake_db(monkeypatch):
    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(True, sql))
    monkeypatch.setattr(
        pipeline,
        "run_guarded",
        lambda conn, sql: SimpleNamespace(columns=("n",), rows=((150,),)),
    )


def ask_once(ask, question="How many customers are there?"):
    return answer_question(
        question,
        conn=CONN,
        schema=SCHEMA,
        dictionary=DICTIONARY,
        dialect=DIALECT,
        today=TODAY,
        ask=ask,
    )


def test_executed_answer_has_plain_english_lines(fake_db):
    answer = ask_once(lambda messages: reply(COUNT_ALL))
    assert answer.ok
    assert answer.explanation
    assert any("organizations" in line for line in answer.explanation)
    assert all(isinstance(line, str) for line in answer.explanation)


def test_refusal_has_no_explanation(fake_db):
    refusal = json.dumps({"sql": "", "assumptions": [], "reason": "No table holds uptime."})
    answer = answer_question(
        "What is the server uptime?",
        conn=CONN,
        schema=SCHEMA,
        dictionary=DICTIONARY,
        dialect=DIALECT,
        today=TODAY,
        ask=lambda messages: reply(text=refusal),
        refusal_contract=True,
    )
    assert answer.refused and answer.explanation == []


def test_failed_answer_has_no_explanation(monkeypatch):
    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(False, "bad"))
    answer = ask_once(lambda messages: reply(COUNT_ALL), question="Count customers")
    assert not answer.ok
    assert answer.explanation == []


def test_explainer_failure_gives_empty_list_and_keeps_the_answer(fake_db, monkeypatch):
    def broken(sql, dialect_name, dictionary=None):
        raise RuntimeError("explainer bug")

    monkeypatch.setattr(pipeline, "explain_sql", broken)
    answer = ask_once(lambda messages: reply(COUNT_ALL))
    assert answer.ok and answer.rows == [[150]]
    assert answer.explanation == []


def test_explanation_uses_the_profile_dialect_name(fake_db, monkeypatch):
    seen = []

    def spy(sql, dialect_name, dictionary=None):
        seen.append((dialect_name, dictionary is DICTIONARY))
        return ["Reads organizations."]

    monkeypatch.setattr(pipeline, "explain_sql", spy)
    answer = ask_once(lambda messages: reply(COUNT_ALL))
    assert seen == [(DIALECT.name, True)]
    assert answer.explanation == ["Reads organizations."]
