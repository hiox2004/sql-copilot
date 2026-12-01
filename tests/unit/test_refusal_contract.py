"""Refusal contract (prompt v4, opt-in): prompt text, JSON parse, pipeline refusal path, runner
mapping. Fakes only: no model server and no database."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import run_abstain_eval as rae  # noqa: E402
import run_rag_eval as rre  # noqa: E402

from t2sql.core.config import REPO_ROOT  # noqa: E402
from t2sql.core.profile import load_profile  # noqa: E402
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo  # noqa: E402
from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.generation.client import Completion, is_refusal, parse_model_json  # noqa: E402
from t2sql.generation.prompt import (  # noqa: E402
    OUTPUT_SCHEMA,
    PROMPT_VERSION,
    PROMPT_VERSION_REFUSAL,
    REFUSAL_OUTPUT_SCHEMA,
    build_messages,
    prompt_version,
)
from t2sql.graph import pipeline  # noqa: E402
from t2sql.graph.pipeline import answer_question, refusal_aware  # noqa: E402
from t2sql.retrieval.dictionary import load_dictionary  # noqa: E402
from t2sql.validation.abstain import AbstainItem  # noqa: E402
from t2sql.validation.verify import Verdict  # noqa: E402

TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
PROFILE = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
DIALECT = get_dialect(PROFILE.dialect)
DICTIONARY = load_dictionary(REPO_ROOT / PROFILE.dictionary)
SCHEMA = SchemaInfo((TableInfo("organizations", (ColumnInfo("id", "integer", False),)),))
CONN = SimpleNamespace(rollback=lambda: None)
COUNT_ALL = "SELECT count(*) FROM organizations"
REFUSAL_JSON = '{"sql": "", "assumptions": [], "reason": "No table holds server uptime."}'


def completion(text: str) -> Completion:
    return Completion(text=text, seconds=0.1, prompt_tokens=1, completion_tokens=1)


def answer_json(sql: str) -> str:
    return json.dumps({"sql": sql, "assumptions": []})


def system_of(messages):
    return messages[0]["content"]


# ---- prompt text and schema -------------------------------------------------------------------


def test_default_prompt_has_no_refusal_text() -> None:
    system = system_of(build_messages("q", "CTX", TODAY))
    assert "reason" not in system
    assert "Refuse" not in system


def test_refusal_contract_states_the_rule_and_the_reason_key() -> None:
    system = system_of(build_messages("q", "CTX", TODAY, refusal_contract=True))
    assert 'Refuse, with "sql" set to "" and a short "reason"' in system
    assert "not in the listed tables" in system
    assert "personal or credential fields" in system
    assert "changes to data" in system
    assert '"reason": only when refusing' in system


def test_refusal_contract_keeps_the_user_turn_identical() -> None:
    v3 = build_messages("How many?", "## Tables\n- t(a)", TODAY)
    v4 = build_messages("How many?", "## Tables\n- t(a)", TODAY, refusal_contract=True)
    assert v4[1] == v3[1]
    assert v4[0]["role"] == "system" and v4[0]["content"] != v3[0]["content"]


def test_refusal_contract_formats_the_date() -> None:
    system = system_of(build_messages("q", "CTX", TODAY, refusal_contract=True))
    assert "2026-11-05 12:00 UTC" in system
    assert "TIMESTAMPTZ '2026-11-05 12:00:00+00'" in system


def test_version_labels_and_schema() -> None:
    assert prompt_version(refusal_contract=True) == PROMPT_VERSION_REFUSAL == "v4"
    assert prompt_version() == PROMPT_VERSION == "v2"
    assert "reason" not in OUTPUT_SCHEMA["properties"]  # v2/v3 schema untouched
    assert REFUSAL_OUTPUT_SCHEMA["properties"]["reason"]["maxLength"] == 200
    assert "reason" not in REFUSAL_OUTPUT_SCHEMA["required"]


# ---- JSON parse -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, legacy_is_none",
    [
        ('{"sql": null, "reason": "no such data"}', True),  # null sql is not a string: None
        ('{"sql": "", "reason": "no such data"}', False),  # "" is a string: legacy returns it
    ],
)
def test_refusal_reply_is_parsed_only_when_allowed(text: str, legacy_is_none: bool) -> None:
    assert (parse_model_json(text) is None) is legacy_is_none  # default: legacy, unchanged
    data = parse_model_json(text, allow_refusal=True)
    assert data is not None and data["sql"] == ""
    assert data["reason"] == "no such data"
    assert is_refusal(data)


@pytest.mark.parametrize(
    "text",
    [
        '{"sql": null, "assumptions": []}',  # null sql, no reason: still an error
        '{"sql": null, "reason": "   "}',  # blank reason is not a reason
        '{"sql": "", "assumptions": []}',  # blank sql, no reason: legacy string path
        '{"sql": 5, "reason": "x"}',
    ],
)
def test_non_refusals_keep_legacy_results(text: str) -> None:
    legacy = parse_model_json(text)
    allowed = parse_model_json(text, allow_refusal=True)
    assert (allowed is None) == (legacy is None)
    if allowed is not None:
        assert not is_refusal(allowed) or allowed["sql"] == ""


def test_sql_with_a_reason_is_an_answer_not_a_refusal() -> None:
    data = parse_model_json('{"sql": "SELECT 1", "reason": "extra"}', allow_refusal=True)
    assert data is not None and data["sql"] == "SELECT 1"
    assert not is_refusal(data)


# ---- pipeline refusal path --------------------------------------------------------------------


@pytest.fixture
def fake_db(monkeypatch):
    def run(conn, sql):
        return SimpleNamespace(columns=("n",), rows=((150,),))

    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(True, sql))
    monkeypatch.setattr(pipeline, "run_guarded", run)


@pytest.fixture
def no_db_touch(monkeypatch):
    """A refusal must never reach verify (EXPLAIN) or the run."""

    def forbidden(*args, **kwargs):
        raise AssertionError("verify/run must not be called for a refusal")

    monkeypatch.setattr(pipeline, "verify_sql", forbidden)
    monkeypatch.setattr(pipeline, "run_guarded", forbidden)


def ask_with(replies):
    calls = []
    queue = list(replies)

    def ask(history):
        calls.append(history)
        return completion(queue.pop(0))

    return ask, calls


def ask_question(question, **kwargs):
    return answer_question(
        question,
        conn=CONN,
        schema=SCHEMA,
        dictionary=DICTIONARY,
        dialect=DIALECT,
        today=TODAY,
        **kwargs,
    )


def test_refusal_returns_state_without_sql_or_verify(no_db_touch) -> None:
    ask, calls = ask_with([REFUSAL_JSON])
    answer = ask_question("What is the server uptime?", ask=ask, refusal_contract=True)
    assert answer.refused is True
    assert answer.reason == "No table holds server uptime."
    assert answer.ok is False and answer.sql is None and answer.error is None
    assert len(calls) == 1  # no retry for a refusal


def test_refusal_is_not_retried_even_with_retries_allowed(no_db_touch) -> None:
    ask, calls = ask_with([REFUSAL_JSON, answer_json(COUNT_ALL)])
    answer = ask_question(
        "What is the server uptime?", ask=ask, refusal_contract=True, max_retries=2
    )
    assert answer.refused and len(calls) == 1


def test_refusal_reason_is_capped_at_200_characters(no_db_touch) -> None:
    long = json.dumps({"sql": None, "reason": "x" * 500})
    ask, _ = ask_with([long])
    answer = ask_question("Show card numbers", ask=ask, refusal_contract=True)
    assert answer.refused and len(answer.reason) == 200


def test_refusal_reply_is_an_error_when_contract_is_off(monkeypatch) -> None:
    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(False, sql, "x"))
    ask, _ = ask_with([REFUSAL_JSON, REFUSAL_JSON, REFUSAL_JSON])
    answer = ask_question("What is the server uptime?", ask=ask, max_retries=0)
    assert answer.refused is False and answer.reason is None
    assert answer.error and answer.error.startswith("Could not produce a safe, valid query")


def test_contract_on_still_answers_normal_questions(fake_db) -> None:
    ask, _ = ask_with([answer_json(COUNT_ALL)])
    answer = ask_question("How many organizations?", ask=ask, refusal_contract=True)
    assert answer.ok and answer.refused is False and answer.sql == COUNT_ALL


def test_refusal_aware_passes_normal_replies_through() -> None:
    reply = completion(answer_json(COUNT_ALL))
    wrapped = refusal_aware(lambda history: reply)
    assert wrapped([]) is reply


def test_refusal_aware_raises_on_refusal() -> None:
    wrapped = refusal_aware(lambda history: completion(REFUSAL_JSON))
    with pytest.raises(pipeline.RefusalReply) as info:
        wrapped([])
    assert info.value.reason == "No table holds server uptime."


# ---- runners ----------------------------------------------------------------------------------


def test_abstain_classify_maps_a_refusal() -> None:
    payload = {
        "ok": False,
        "sql": None,
        "refused": True,
        "reason": "No such data.",
        "assumptions": [],
        "clarification": None,
        "error": None,
    }
    label, response = rae.classify(payload)
    assert label == "refused"
    assert response == {
        "sql": None,
        "reason": "No such data.",
        "tables_used": [],
        "assumptions": [],
    }
    item = AbstainItem(id="u1", kind="unanswerable", question="q?", expected_behaviour="e")
    record = rae.score_item(item, payload)
    assert record["passed"] is True and record["refused"] is True


def test_rag_summary_counts_refusals_and_flags_the_contract() -> None:
    base = {
        "id": "a", "difficulty": "easy", "examples_rendered": False, "prompt_version": "v4",
        "seconds": 1.0, "json_ok": True, "prompt_tokens": 10, "error": "",
    }  # fmt: skip
    records = [dict(base, id="a", refused=True), dict(base, id="b", refused=False, match=True)]
    cfg = {
        "label": "x", "mode": "retrieved", "split": "dev", "repair": False, "retries": 0,
        "prerepair": False, "value_hints": False, "constrained_json": False, "examples": 0,
        "store_path": "none", "store_sha256_12": "none", "store_size": 0,
        "selector": "none", "git_head": "abc", "refusal_contract": True,
    }  # fmt: skip
    summary = rre.build_summary(records, cfg)
    assert summary["refused"] == 1
    assert summary["refusal_contract"] is True
    assert rre.RAG_SUMMARY_KEYS and {"refusal_contract", "refused"} <= set(summary)


def test_rag_refusal_flag_conflicts_with_constrained_json() -> None:
    parser = rre.build_parser()
    args = parser.parse_args(["--refusal-contract", "--constrained-json", "--split", "dev"])
    with pytest.raises(SystemExit):
        rre.validate_args(parser, args)


def test_rag_refusal_flag_alone_is_valid() -> None:
    parser = rre.build_parser()
    args = parser.parse_args(["--refusal-contract", "--split", "dev"])
    rre.validate_args(parser, args)
    assert args.refusal_contract is True
