"""The refusal fields of /ask: refused, reason, trust none. Fakes only: no model, no database."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from api.main import create_app
from fastapi.testclient import TestClient

from api import main as api_main
from t2sql.core.config import Settings
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.generation.client import Completion
from t2sql.graph import pipeline
from t2sql.retrieval.example_service import ExampleService
from t2sql.validation.verify import Verdict

SETTINGS = Settings.from_env(env_file=None)
SCHEMA = SchemaInfo((TableInfo("organizations", (ColumnInfo("id", "integer", False),)),))
COUNT_SQL = "SELECT count(*) FROM organizations"
PLACEHOLDER_SQL = "SELECT NULL AS server_uptime FROM organizations"
PLACEHOLDER_REASON = "the data needed for this question is not in the database (placeholder query)"
QUESTION = "What is the server uptime?"


def reply(text: str) -> Completion:
    return Completion(text=text, seconds=0.1, prompt_tokens=1, completion_tokens=1)


def sql_reply(sql: str) -> Completion:
    return reply(json.dumps({"sql": sql, "tables_used": [], "assumptions": []}))


REFUSAL = reply(
    json.dumps({"sql": "", "assumptions": [], "reason": "No table holds server uptime."})
)


@pytest.fixture
def no_db(monkeypatch):
    calls = {"verify": 0, "run": 0}

    def fake_open(self):
        self._schema = SCHEMA
        return SimpleNamespace(rollback=lambda: None)

    def verify(conn, sql, **kwargs):
        calls["verify"] += 1
        return Verdict(True, sql)

    def run(conn, sql):
        calls["run"] += 1
        return SimpleNamespace(columns=["n"], rows=[(150,)])

    monkeypatch.setattr(api_main.Copilot, "_open", fake_open)
    monkeypatch.setattr(pipeline, "verify_sql", verify)
    monkeypatch.setattr(pipeline, "run_guarded", run)
    return calls


def make_client(tmp_path, ask, settings=None):
    settings = settings or replace(SETTINGS, feedback_path=tmp_path / "feedback.jsonl")
    app = create_app(
        ask=ask,
        settings=settings,
        examples=ExampleService([], selector="lexical", k=0),
    )
    return TestClient(app)


def test_settings_default_is_refusal_contract_on():
    assert SETTINGS.refusal_contract is True


def test_model_refusal_is_returned_as_refused(tmp_path, no_db):
    client = make_client(tmp_path, lambda messages: REFUSAL)
    body = client.post("/ask", json={"question": QUESTION}).json()
    assert body["refused"] is True
    assert body["reason"] == "No table holds server uptime."
    assert body["ok"] is False
    assert body["sql"] is None
    assert body["rows"] == [] and body["columns"] == []
    assert body["trust"] == {"state": "none", "reasons": [], "agreement": None}
    assert no_db == {"verify": 0, "run": 0}


def test_placeholder_is_refused_and_never_run(tmp_path, no_db):
    client = make_client(tmp_path, lambda messages: sql_reply(PLACEHOLDER_SQL))
    body = client.post("/ask", json={"question": QUESTION}).json()
    assert body["refused"] is True
    assert body["reason"] == PLACEHOLDER_REASON
    assert body["sql"] is None
    assert body["trust"]["state"] == "none"
    assert no_db == {"verify": 0, "run": 0}


def test_ordinary_answer_has_refused_false_and_no_reason(tmp_path, no_db):
    client = make_client(tmp_path, lambda messages: sql_reply(COUNT_SQL))
    body = client.post("/ask", json={"question": "How many customers?"}).json()
    assert body["refused"] is False
    assert body["reason"] is None
    assert body["ok"] is True
    assert body["rows"] == [[150]]


def test_contract_off_turns_the_refusal_path_off(tmp_path, no_db):
    settings = replace(SETTINGS, refusal_contract=False, feedback_path=tmp_path / "feedback.jsonl")
    # With the contract off the model's refusal text is not a refusal: it is just bad JSON.
    client = make_client(tmp_path, lambda messages: REFUSAL, settings=settings)
    body = client.post("/ask", json={"question": QUESTION}).json()
    assert body["refused"] is False
    assert body["reason"] is None
    # The empty SQL went down the ordinary path: verify was called (here a fake that accepts it).
    assert no_db["verify"] == 1
