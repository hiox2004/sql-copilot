"""A reply with no SQL is a refusal under the refusal contract (v4): no repair, nothing executed.

Fakes only: no model server, no database. Before this fix an empty `sql` went through verify and
the repair loop ("expected 1 statement, got 0"). With the contract off the old path is unchanged.
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.core.profile import load_profile
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.dialects import get_dialect
from t2sql.generation.client import Completion, no_sql_reply_reason, sql_has_no_statement
from t2sql.graph import pipeline
from t2sql.graph.pipeline import GENERIC_REFUSAL_REASON, answer_question
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.verify import Verdict

TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
PROFILE = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
DIALECT = get_dialect(PROFILE.dialect)
DICTIONARY = load_dictionary(REPO_ROOT / PROFILE.dictionary)
SCHEMA = SchemaInfo((TableInfo("organizations", (ColumnInfo("id", "integer", False),)),))
COUNT_ALL = "SELECT count(*) FROM organizations"
QUESTION = "What is the CEO's favourite colour?"
CONN = SimpleNamespace(rollback=lambda: None)

EMPTY_WITH_ASSUMPTIONS = json.dumps(
    {"sql": "", "assumptions": ["The database holds no personal preferences."]}
)
EMPTY_WITH_REASON = json.dumps({"sql": "", "assumptions": [], "reason": "No CEO data here."})
EMPTY_NO_TEXT = json.dumps({"sql": "", "assumptions": []})
NULL_SQL = json.dumps({"sql": None})
BLANK_SQL = json.dumps({"sql": "  "})
COMMENT_SQL = json.dumps({"sql": "-- none"})
BLOCK_COMMENT_SQL = json.dumps({"sql": "/* no query */ ;"})
REAL_SQL = json.dumps({"sql": COUNT_ALL, "assumptions": []})


def completion(text: str) -> Completion:
    return Completion(text=text, seconds=0.1, prompt_tokens=1, completion_tokens=1)


@pytest.fixture
def db_calls(monkeypatch):
    seen = {"verify": [], "run": []}

    def verify(conn, sql, **kwargs):
        seen["verify"].append(sql)
        return Verdict(True, sql)

    def run(conn, sql):
        seen["run"].append(sql)
        return SimpleNamespace(columns=("n",), rows=((150,),))

    monkeypatch.setattr(pipeline, "verify_sql", verify)
    monkeypatch.setattr(pipeline, "run_guarded", run)
    return seen


def ask_once(ask, **kwargs):
    return answer_question(
        QUESTION,
        conn=CONN,
        schema=SCHEMA,
        dictionary=DICTIONARY,
        dialect=DIALECT,
        today=TODAY,
        ask=ask,
        **kwargs,
    )


def fake_model(*texts):
    replies = iter(texts)
    calls = []

    def ask(messages):
        calls.append(messages)
        return completion(next(replies))

    return ask, calls


@pytest.mark.parametrize(
    "text",
    [
        EMPTY_WITH_ASSUMPTIONS,
        EMPTY_WITH_REASON,
        EMPTY_NO_TEXT,
        NULL_SQL,
        BLANK_SQL,
        COMMENT_SQL,
        BLOCK_COMMENT_SQL,
    ],
)
def test_no_sql_reply_is_refused_without_retry(db_calls, text):
    ask, calls = fake_model(text, REAL_SQL)  # a second reply must never be asked for
    answer = ask_once(ask, refusal_contract=True)
    assert answer.refused is True
    assert answer.ok is False and answer.sql is None
    assert answer.rows == [] and answer.columns == []
    assert len(calls) == 1  # zero repair retries
    assert db_calls == {"verify": [], "run": []}  # nothing verified, nothing executed


def test_reason_is_used_when_present():
    ask, _ = fake_model(EMPTY_WITH_REASON)
    assert ask_once(ask, refusal_contract=True).reason == "No CEO data here."


def test_first_assumption_is_used_when_no_reason(db_calls):
    ask, _ = fake_model(EMPTY_WITH_ASSUMPTIONS)
    answer = ask_once(ask, refusal_contract=True)
    assert answer.reason == "The database holds no personal preferences."


@pytest.mark.parametrize("text", [EMPTY_NO_TEXT, NULL_SQL, BLANK_SQL, COMMENT_SQL])
def test_generic_reason_when_no_text(db_calls, text):
    ask, _ = fake_model(text)
    answer = ask_once(ask, refusal_contract=True)
    assert answer.reason == GENERIC_REFUSAL_REASON
    assert answer.reason == "I could not write a query for this question."


def test_refusal_has_no_trust_claim(db_calls):
    ask, _ = fake_model(EMPTY_WITH_REASON)
    answer = ask_once(ask, refusal_contract=True)
    assert answer.trust_state == "none" and answer.trust_reasons == []


def test_real_sql_still_goes_through_verify_and_run(db_calls):
    ask, calls = fake_model(REAL_SQL)
    answer = ask_once(ask, refusal_contract=True)
    assert answer.ok is True and answer.refused is False
    assert db_calls["verify"] == [COUNT_ALL]
    assert db_calls["run"]
    assert len(calls) == 1


def test_bad_sql_still_repairs_with_contract_on(db_calls, monkeypatch):
    verdicts = iter([Verdict(False, "x", "column y does not exist"), Verdict(True, COUNT_ALL)])
    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: next(verdicts))
    ask, calls = fake_model(json.dumps({"sql": "SELECT y FROM organizations"}), REAL_SQL)
    answer = ask_once(ask, refusal_contract=True, prerepair=False)
    assert answer.ok is True and answer.refused is False
    assert len(calls) == 2  # a real but wrong query is still repaired


def test_no_sql_reply_after_a_repair_turn_is_also_refused(db_calls, monkeypatch):
    monkeypatch.setattr(
        pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(False, sql, "bad column")
    )
    ask, calls = fake_model(json.dumps({"sql": "SELECT y FROM organizations"}), EMPTY_NO_TEXT)
    answer = ask_once(ask, refusal_contract=True, prerepair=False)
    assert answer.refused is True
    assert len(calls) == 2
    assert db_calls["run"] == []


def test_contract_off_keeps_the_old_path(db_calls, monkeypatch):
    verdicts = iter([Verdict(False, "", "expected 1 statement, got 0")] * 3)
    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: next(verdicts))
    ask, calls = fake_model(EMPTY_NO_TEXT, EMPTY_NO_TEXT, EMPTY_NO_TEXT)
    answer = ask_once(ask, refusal_contract=False)
    assert answer.refused is False
    assert answer.ok is False
    assert answer.error and "Could not produce" in answer.error
    assert len(calls) == 3  # the legacy path still retries


@pytest.mark.parametrize(
    "sql, empty",
    [
        ("", True),
        ("   \n\t", True),
        (None, True),
        ("-- none", True),
        ("/* nothing */", True),
        (";", True),
        ("SELECT 1", False),
        ("-- note\nSELECT 1", False),
        (5, False),
    ],
)
def test_sql_has_no_statement(sql, empty):
    assert sql_has_no_statement(sql) is empty


def test_no_sql_reply_reason_ignores_non_json_and_real_sql():
    assert no_sql_reply_reason("I cannot help with that.") is None
    assert no_sql_reply_reason(REAL_SQL) is None
    assert no_sql_reply_reason(EMPTY_NO_TEXT) == ""
