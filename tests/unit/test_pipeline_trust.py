"""Trust layer in the pipeline: sampled agreement, flags, and the clarification step.

No model server, no database. The model is a fake `ask` / `sample`, the database calls are
replaced by a function that returns rows based on the SQL text, and the Guard is the real one.
"""

import json
import threading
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
COUNT_SOME = "SELECT count(*) FROM organizations WHERE id > 0"
CONN = SimpleNamespace(rollback=lambda: None)


def reply(sql: str) -> Completion:
    body = json.dumps({"sql": sql, "tables_used": [], "assumptions": []})
    return Completion(text=body, seconds=0.1, prompt_tokens=1, completion_tokens=1)


@pytest.fixture
def fake_db(monkeypatch):
    """Row counts follow the SQL: the plain count gives 150, a WHERE filter gives 99."""

    def run(conn, sql):
        count = 99 if "WHERE" in sql.upper() else 150
        return SimpleNamespace(columns=("n",), rows=((count,),))

    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(True, sql))
    monkeypatch.setattr(pipeline, "run_guarded", run)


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


def test_defaults_make_no_extra_model_call(fake_db):
    calls = []

    def ask(messages):
        calls.append(messages)
        return reply(COUNT_ALL)

    answer = ask_once("How many customers are there?", ask=ask)
    assert len(calls) == 1
    assert answer.ok and answer.rows == [[150]]
    assert answer.sql.startswith(COUNT_ALL)
    assert answer.agreement is None
    assert answer.sample_seconds == 0.0
    assert answer.clarification is None
    assert answer.trust_state == "check"  # agreement not measured is never confident
    assert any("not measured" in r for r in answer.trust_reasons)


def test_explicit_zero_samples_is_the_same_as_default(fake_db):
    question = "How many customers are there?"
    base = ask_once(question, ask=lambda m: reply(COUNT_ALL))
    zero = ask_once(question, ask=lambda m: reply(COUNT_ALL), trust_samples=0, sample=None)
    assert (base.ok, base.sql, base.rows, base.attempts) == (
        zero.ok, zero.sql, zero.rows, zero.attempts
    )
    assert (base.trust_state, base.trust_reasons, base.agreement) == (
        zero.trust_state,
        zero.trust_reasons,
        zero.agreement,
    )


def test_disagreeing_samples_give_check_and_an_agreement_share(fake_db):
    seen_temperatures = []
    lock = threading.Lock()

    def sample(messages, temperature):
        with lock:
            seen_temperatures.append(temperature)
        # Two of three samples filter (99 rows), one matches the greedy answer (150 rows).
        return reply(COUNT_SOME if len(seen_temperatures) != 2 else COUNT_ALL)

    answer = ask_once(
        "How many customers are there?",
        ask=lambda m: reply(COUNT_ALL),
        trust_samples=3,
        trust_temperature=0.7,
        sample=sample,
    )
    assert answer.ok
    assert seen_temperatures == [0.7, 0.7, 0.7]
    # greedy + 1 matching sample out of 4 answers
    assert answer.agreement == pytest.approx(0.5)
    assert answer.trust_state == "check"
    assert any("different answers" in r or "agree" in r for r in answer.trust_reasons)
    assert answer.sample_seconds >= 0.0


def test_unanimous_samples_with_no_flags_are_confident(fake_db):
    answer = ask_once(
        "How many customers are there?",
        ask=lambda m: reply(COUNT_ALL),
        trust_samples=3,
        sample=lambda m, t: reply(COUNT_ALL),
    )
    assert answer.agreement == 1.0
    assert answer.trust_state == "confident"
    assert answer.trust_reasons == ["All sampled answers agree and no checks were raised."]


def test_failed_samples_count_as_disagreement(fake_db):
    def broken(messages, temperature):
        raise RuntimeError("model down")

    answer = ask_once(
        "How many customers are there?",
        ask=lambda m: reply(COUNT_ALL),
        trust_samples=3,
        sample=broken,
    )
    assert answer.ok  # the greedy answer still stands
    assert answer.agreement == pytest.approx(0.25)  # 1 of 4 answers (the greedy one)
    assert answer.trust_state == "check"


def test_unsafe_sample_sql_is_refused_and_disagrees(fake_db):
    answer = ask_once(
        "How many customers are there?",
        ask=lambda m: reply(COUNT_ALL),
        trust_samples=1,
        sample=lambda m, t: reply("DELETE FROM organizations"),
    )
    assert answer.ok
    assert answer.agreement == pytest.approx(0.5)
    assert answer.trust_state == "check"


def test_flags_on_the_greedy_answer_keep_it_out_of_confident(fake_db):
    """A dollars question answered in cents-looking data is flagged; unanimity does not hide it."""
    sql = "SELECT sum(amount_cents) AS total_dollars FROM payments"
    answer = ask_once(
        "What was total revenue in dollars?",
        ask=lambda m: reply(sql),
        trust_samples=1,
        sample=lambda m, t: reply(sql),
    )
    assert answer.agreement == 1.0
    assert answer.trust_state == "check"
    assert any("cents" in r for r in answer.trust_reasons)


def test_ambiguous_question_returns_clarification_without_a_model_call(fake_db):
    def never(messages):
        raise AssertionError("the model must not be called for an ambiguous question")

    answer = ask_once("Show me the recent orders", ask=never, check_ambiguity=True)
    assert answer.clarification and "recent" in answer.clarification
    assert answer.ok is False
    assert answer.sql is None
    assert answer.trust_state == "none"


def test_ambiguity_check_is_off_by_default(fake_db):
    answer = ask_once("Show me the recent orders", ask=lambda m: reply(COUNT_ALL))
    assert answer.clarification is None
    assert answer.ok


def test_clear_question_is_not_clarified(fake_db):
    answer = ask_once(
        "How many customers were active in the last 7 days?",
        ask=lambda m: reply(COUNT_ALL),
        check_ambiguity=True,
    )
    assert answer.clarification is None


def test_unparseable_model_reply_is_unanswered(fake_db):
    answer = ask_once(
        "How many customers are there?",
        ask=lambda m: Completion("not json", 0.1, 1, 1),
        max_retries=0,
        trust_samples=2,
        sample=lambda m, t: reply(COUNT_ALL),
    )
    assert answer.ok is False
    assert answer.trust_state == "none"
    assert answer.trust_reasons
    assert answer.agreement is None


@pytest.mark.parametrize("bad", [5, -1, True, 1.5])
def test_bad_trust_samples_are_refused(bad):
    with pytest.raises(ValueError):
        ask_once(
            "How many customers are there?",
            ask=lambda m: reply(COUNT_ALL),
            trust_samples=bad,
            sample=lambda m, t: reply(COUNT_ALL),
        )


def test_samples_need_a_sampler():
    with pytest.raises(ValueError):
        ask_once("How many customers are there?", ask=lambda m: reply(COUNT_ALL), trust_samples=2)
