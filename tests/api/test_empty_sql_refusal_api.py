"""/ask with a model reply that has no SQL: refused=True, the reason, no retry, nothing executed.

Fakes only: no model server, no database. Covers the failing case from entry 056.
"""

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
QUESTION = "What is the CEO's favourite colour?"
GENERIC = "I could not write a query for this question."


def reply(text: str) -> Completion:
    return Completion(text=text, seconds=0.1, prompt_tokens=1, completion_tokens=1)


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


@pytest.mark.parametrize(
    "payload, expected_reason",
    [
        (
            {"sql": "", "assumptions": ["No CEO preferences are stored."]},
            "No CEO preferences are stored.",
        ),
        ({"sql": "", "assumptions": [], "reason": "Not in the database."}, "Not in the database."),
        ({"sql": "", "assumptions": []}, GENERIC),
        ({"sql": None}, GENERIC),
        ({"sql": "  "}, GENERIC),
        ({"sql": "-- none"}, GENERIC),
    ],
)
def test_no_sql_reply_is_a_refusal_over_the_api(tmp_path, no_db, payload, expected_reason):
    calls = []

    def ask(messages):
        calls.append(messages)
        return reply(json.dumps(payload))

    client = make_client(tmp_path, ask)
    response = client.post("/ask", json={"question": QUESTION})
    assert response.status_code == 200
    body = response.json()
    assert body["refused"] is True
    assert body["ok"] is False
    assert body["reason"] == expected_reason
    assert body["error"] is None  # a refusal is not an error
    assert body["sql"] is None
    assert body["rows"] == [] and body["columns"] == []
    assert body["trust"] == {"state": "none", "reasons": [], "agreement": None}
    assert len(calls) == 1  # no repair retry
    assert no_db == {"verify": 0, "run": 0}


def test_proper_refusal_object_still_refuses(tmp_path, no_db):
    text = json.dumps({"sql": "", "assumptions": [], "reason": "No table holds colours."})
    client = make_client(tmp_path, lambda messages: reply(text))
    body = client.post("/ask", json={"question": QUESTION}).json()
    assert body["refused"] is True
    assert body["reason"] == "No table holds colours."
    assert no_db == {"verify": 0, "run": 0}
