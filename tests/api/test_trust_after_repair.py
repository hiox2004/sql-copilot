"""The /trust samples use the prompt of the call that made the answer's SQL, after a repair turn.

No database and no model: the connection, verify and run are fakes, and the model is a list.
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
BAD = "SELECT wrong FROM organizations"
GOOD = "SELECT count(*) FROM organizations"
QUESTION = "How many customers are there?"


def reply(sql: str) -> Completion:
    body = json.dumps({"sql": sql, "tables_used": [], "assumptions": []})
    return Completion(text=body, seconds=0.1, prompt_tokens=1, completion_tokens=1)


@pytest.fixture
def repaired(monkeypatch):
    """The model writes BAD first, GOOD after the repair turn. Verify rejects BAD only."""

    def fake_open(self):
        self._schema = SCHEMA
        return SimpleNamespace(rollback=lambda: None)

    def verify(conn, sql, **kwargs):
        if sql == BAD:
            return Verdict(False, sql, "column wrong does not exist")
        return Verdict(True, sql)

    monkeypatch.setattr(api_main.Copilot, "_open", fake_open)
    monkeypatch.setattr(pipeline, "verify_sql", verify)
    monkeypatch.setattr(
        pipeline, "run_guarded", lambda conn, sql: SimpleNamespace(columns=["n"], rows=((150,),))
    )
    replies = iter([BAD, GOOD])
    asks: list[list[dict[str, str]]] = []
    sampled: list[list[dict[str, str]]] = []

    def ask(messages):
        asks.append([dict(m) for m in messages])
        return reply(next(replies))

    def sample(messages, temperature):
        sampled.append(messages)
        return reply(GOOD)

    return SimpleNamespace(ask=ask, sample=sample, asks=asks, sampled=sampled)


def test_trust_samples_after_repair_use_the_repair_prompt(tmp_path, repaired):
    settings = replace(SETTINGS, feedback_path=tmp_path / "f.jsonl", trust_samples=2)
    app = create_app(
        ask=repaired.ask,
        settings=settings,
        examples=ExampleService([], selector="lexical", k=0),
        sample=repaired.sample,
    )
    client = TestClient(app)
    payload = client.post("/ask", json={"question": QUESTION}).json()
    assert payload["ok"] is True
    assert payload["trust"]["state"] == "checking"
    assert len(repaired.asks) == 2  # the bad reply, then the repair turn that worked
    assert repaired.sampled == []  # /ask never samples

    checked = client.post(f"/trust/{payload['answer_id']}").json()
    assert checked["trust"]["agreement"] == 1.0
    assert len(repaired.sampled) == 2
    final_prompt = repaired.asks[1]
    for messages in repaired.sampled:
        assert messages == final_prompt
        assert messages != repaired.asks[0]
    assert any(m["role"] == "assistant" and BAD in m["content"] for m in final_prompt)
