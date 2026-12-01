"""The `explanation` field of /ask: present on executed answers, [] on refusals and withheld PII.

Fakes only: a fake model, a fake connection and a fake run. No model server and no database.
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
SCHEMA = SchemaInfo(
    (
        TableInfo("organizations", (ColumnInfo("id", "integer", False),)),
        TableInfo("users", (ColumnInfo("id", "integer", False), ColumnInfo("email", "text", True))),
    )
)
COUNT_SQL = "SELECT count(*) FROM organizations"
PII_SQL = "SELECT email FROM users"
REFUSAL = json.dumps({"sql": "", "assumptions": [], "reason": "No table holds uptime."})
EXISTING_KEYS = {
    "ok", "question", "sql", "columns", "rows", "truncated", "tables_used", "assumptions",
    "attempts", "fallback", "prerepaired", "seconds", "error", "examples_used", "trust",
    "clarification", "refused", "reason", "answer_id", "sample_seconds",
}


def reply(sql: str | None = None, text: str | None = None) -> Completion:
    body = text if text is not None else json.dumps(
        {"sql": sql, "tables_used": [], "assumptions": []}
    )
    return Completion(text=body, seconds=0.1, prompt_tokens=1, completion_tokens=1)


@pytest.fixture
def fake_db(monkeypatch):
    def fake_open(self):
        self._schema = SCHEMA
        return SimpleNamespace(rollback=lambda: None)

    def run(conn, sql):
        if "email" in sql:
            return SimpleNamespace(columns=["email"], rows=[("a@b.c",)])
        return SimpleNamespace(columns=["n"], rows=[(150,)])

    monkeypatch.setattr(api_main.Copilot, "_open", fake_open)
    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(True, sql))
    monkeypatch.setattr(pipeline, "run_guarded", run)


def client_for(tmp_path, model_output, refusal=False):
    """model_output is a JSON text (refusal) or a bare SQL string (answer)."""
    def ask(messages):
        if model_output.startswith("{"):
            return reply(text=model_output)
        return reply(model_output)

    settings = replace(
        SETTINGS,
        feedback_path=tmp_path / "feedback.jsonl",
        trust_samples=0,
        refusal_contract=refusal,
    )
    app = create_app(
        ask=ask, settings=settings, examples=ExampleService([], selector="lexical", k=0)
    )
    return TestClient(app)  # no `with`: the start-up hook would try to reach a database


def test_executed_answer_carries_explanation_and_keeps_old_fields(tmp_path, fake_db):
    body = client_for(tmp_path, COUNT_SQL).post(
        "/ask", json={"question": "How many customers are there?"}
    ).json()
    assert body["ok"] is True
    assert isinstance(body["explanation"], list) and body["explanation"]
    assert all(isinstance(line, str) for line in body["explanation"])
    assert EXISTING_KEYS <= set(body)


def test_refusal_has_empty_explanation(tmp_path, fake_db):
    body = client_for(tmp_path, REFUSAL, refusal=True).post(
        "/ask", json={"question": "What is the server uptime?"}
    ).json()
    assert body["refused"] is True
    assert body["explanation"] == []


def test_withheld_pii_answer_has_empty_explanation(tmp_path, fake_db):
    body = client_for(tmp_path, PII_SQL).post(
        "/ask", json={"question": "List the user emails"}
    ).json()
    assert body["ok"] is False
    assert body["rows"] == [] and body["columns"] == []
    assert body["explanation"] == []
