"""Placeholder refusal in the pipeline (prompt v4 path): no database, no model.

A stand-in query such as SELECT NULL must never reach the Guard, EXPLAIN or the runner when the
refusal contract is on. With the contract off the pipeline behaves as before.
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
from t2sql.graph.pipeline import PLACEHOLDER_REASON, answer_question
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.verify import Verdict

TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
PROFILE = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
DIALECT = get_dialect(PROFILE.dialect)
DICTIONARY = load_dictionary(REPO_ROOT / PROFILE.dictionary)
SCHEMA = SchemaInfo((TableInfo("organizations", (ColumnInfo("id", "integer", False),)),))
COUNT_ALL = "SELECT count(*) FROM organizations"
PLACEHOLDER = "SELECT NULL AS customer_count FROM organizations"
CONN = SimpleNamespace(rollback=lambda: None)


def reply(sql: str) -> Completion:
    body = json.dumps({"sql": sql, "tables_used": [], "assumptions": []})
    return Completion(text=body, seconds=0.1, prompt_tokens=1, completion_tokens=1)


def ask_sequence(*sqls):
    """A fake model that gives the SQL strings in order, one per call."""
    replies = iter(sqls)
    calls = []

    def ask(messages):
        calls.append(messages)
        return reply(next(replies))

    return ask, calls


@pytest.fixture
def db_calls(monkeypatch):
    """Records every verify and run. The verify is OK for the count and fails for nothing else."""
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


def ask_once(question, *, ask, **kwargs):
    return answer_question(
        question,
        conn=CONN,
        schema=SCHEMA,
        dictionary=DICTIONARY,
        dialect=DIALECT,
        today=TODAY,
        ask=ask,
        **kwargs,
    )


def test_placeholder_is_refused_before_guard_and_run(db_calls):
    ask, _ = ask_sequence(PLACEHOLDER)
    answer = ask_once("How many customers are there?", ask=ask, refusal_contract=True)
    assert answer.refused is True
    assert answer.reason == PLACEHOLDER_REASON
    assert answer.ok is False
    assert answer.sql is None
    assert answer.rows == [] and answer.columns == []
    assert db_calls["verify"] == []  # the Guard and EXPLAIN never saw it
    assert db_calls["run"] == []


def test_refusal_shape_has_no_trust_claim(db_calls):
    ask, _ = ask_sequence(PLACEHOLDER)
    answer = ask_once("How many customers are there?", ask=ask, refusal_contract=True)
    assert answer.trust_state == "none"
    assert answer.trust_reasons == []


def test_placeholder_stops_the_repair_loop(db_calls, monkeypatch):
    # First try fails the verify (a bad column, say); the second is a placeholder: stop there.
    verdicts = iter([Verdict(False, COUNT_ALL, "column x does not exist")])

    def verify(conn, sql, **kwargs):
        db_calls["verify"].append(sql)
        return next(verdicts)

    monkeypatch.setattr(pipeline, "verify_sql", verify)
    ask, calls = ask_sequence("SELECT wrong FROM organizations", PLACEHOLDER, COUNT_ALL)
    answer = ask_once(
        "How many customers are there?", ask=ask, refusal_contract=True, prerepair=False
    )
    assert answer.refused is True
    assert len(calls) == 2  # the third reply was never asked for
    assert db_calls["verify"] == ["SELECT wrong FROM organizations"]
    assert db_calls["run"] == []


def test_real_query_still_runs_with_contract_on(db_calls):
    ask, _ = ask_sequence(COUNT_ALL)
    answer = ask_once("How many customers are there?", ask=ask, refusal_contract=True)
    assert answer.ok is True and answer.refused is False
    assert answer.rows == [[150]]
    assert db_calls["run"]


def test_contract_off_keeps_the_old_path(db_calls):
    ask, _ = ask_sequence(PLACEHOLDER)
    answer = ask_once("How many customers are there?", ask=ask, refusal_contract=False)
    # Without the contract the placeholder goes through verify like any other SQL (fake: OK).
    assert answer.refused is False
    assert db_calls["verify"] == [PLACEHOLDER]


@pytest.mark.parametrize(
    "sql", ["SELECT count(*) FROM organizations", "SELECT id FROM organizations"]
)
def test_placeholder_check_ignores_real_queries(db_calls, sql):
    ask, _ = ask_sequence(sql)
    answer = ask_once("How many customers are there?", ask=ask, refusal_contract=True)
    assert answer.refused is False
    assert db_calls["verify"] == [sql]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'unknown' AS customers FROM organizations LIMIT 1",
        "SELECT 0 AS customers FROM organizations",
    ],
)
def test_constant_output_over_a_table_is_refused_with_contract_on(db_calls, sql):
    # A constant column over a real table is a stand-in too, not a confident answer.
    ask, _ = ask_sequence(sql)
    answer = ask_once("How many customers are there?", ask=ask, refusal_contract=True)
    assert answer.refused is True
    assert answer.ok is False and answer.trust_state == "none"
    assert db_calls["verify"] == [] and db_calls["run"] == []
