"""The two-step trust flow: /ask (checking + answer_id) then POST /trust/{answer_id}.

Fakes only: a fake model (`ask` and `sample`), a fake connection, and a run that answers by SQL.
No model server and no database. The answer store is injected, so tests can look inside it.
"""

import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest
from api.main import create_app
from api.pending import PendingAnswer, PendingStore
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
OTHER_SQL = "SELECT count(*) FROM organizations WHERE 1=0"  # a sample that disagrees: 0 not 150
PII_SQL = "SELECT email FROM users"
QUESTION = "How many customers are there?"
PII_VALUE = "a@b.c"
REFUSAL_TEXT = json.dumps({"sql": "", "assumptions": [], "reason": "No table holds uptime."})


def reply(sql: str | None = None, text: str | None = None) -> Completion:
    body = text if text is not None else json.dumps(
        {"sql": sql, "tables_used": [], "assumptions": []}
    )
    return Completion(text=body, seconds=0.1, prompt_tokens=1, completion_tokens=1)


@pytest.fixture
def fake_db(monkeypatch):
    """Every query runs on the fake: rows depend on the SQL, so a disagreeing sample is visible."""

    def fake_open(self):
        self._schema = SCHEMA
        return SimpleNamespace(rollback=lambda: None)

    def run(conn, sql):
        if "where" in sql.lower():  # the guard re-renders SQL, so match the keyword only
            return SimpleNamespace(columns=["n"], rows=[(0,)])
        if "email" in sql:
            return SimpleNamespace(columns=["email"], rows=[(PII_VALUE,)])
        return SimpleNamespace(columns=["n"], rows=[(150,)])

    monkeypatch.setattr(api_main.Copilot, "_open", fake_open)
    monkeypatch.setattr(pipeline, "verify_sql", lambda conn, sql, **kw: Verdict(True, sql))
    monkeypatch.setattr(pipeline, "run_guarded", run)


def settings_with(tmp_path, samples=2, refusal=False):
    return replace(
        SETTINGS,
        feedback_path=tmp_path / "feedback.jsonl",
        trust_samples=samples,
        refusal_contract=refusal,
    )


class Model:
    """Fake greedy model and sampler. Records every call so tests can check the prompts."""

    def __init__(self, greedy_sql=COUNT_SQL, sample_sqls=(COUNT_SQL, COUNT_SQL), text=None):
        self.greedy_sql, self.text = greedy_sql, text
        self.sample_sqls = list(sample_sqls)
        self.ask_calls, self.sample_calls = [], []
        self._lock = threading.Lock()  # samples run in threads: hand out each SQL exactly once

    def ask(self, messages):
        self.ask_calls.append(messages)
        return reply(self.greedy_sql, text=self.text)

    def sample(self, messages, temperature):
        with self._lock:
            index = len(self.sample_calls)
            self.sample_calls.append((messages, temperature))
        return reply(self.sample_sqls[index])


def client_for(model, settings, store=None):
    app = create_app(
        ask=model.ask,
        settings=settings,
        examples=ExampleService([], selector="lexical", k=0),
        sample=model.sample,
        pending=store,
    )
    return TestClient(app)  # no `with`: the start-up hook would try to reach a database


def ask(client, question=QUESTION):
    return client.post("/ask", json={"question": question}).json()


# checking -> confident / check ---------------------------------------------------------------


def test_checking_then_confident_when_every_sample_agrees(tmp_path, fake_db):
    model = Model()
    client = client_for(model, settings_with(tmp_path, samples=2))
    first = ask(client)
    assert first["ok"] is True and first["sql"] == COUNT_SQL
    assert first["trust"]["state"] == "checking" and first["trust"]["agreement"] is None
    assert first["answer_id"]
    assert model.sample_calls == []  # /ask never samples

    checked = client.post(f"/trust/{first['answer_id']}").json()
    assert checked["trust"]["state"] == "confident"
    assert checked["trust"]["agreement"] == 1.0
    assert checked["ok"] is True
    assert len(model.sample_calls) == 2


def test_samples_get_the_same_prompt_and_the_trust_temperature(tmp_path, fake_db):
    model = Model()
    settings = replace(settings_with(tmp_path, samples=2), trust_temperature=0.7)
    client = client_for(model, settings)
    answer_id = ask(client)["answer_id"]
    client.post(f"/trust/{answer_id}")
    greedy_prompt = model.ask_calls[0]
    for messages, temperature in model.sample_calls:
        assert messages == greedy_prompt
        assert temperature == 0.7


def test_checking_then_check_when_a_sample_disagrees(tmp_path, fake_db):
    model = Model(sample_sqls=(OTHER_SQL, COUNT_SQL))
    client = client_for(model, settings_with(tmp_path, samples=2))
    answer_id = ask(client)["answer_id"]
    checked = client.post(f"/trust/{answer_id}").json()
    assert checked["trust"]["state"] == "check"
    assert checked["trust"]["agreement"] == pytest.approx(2 / 3)
    assert any("agree" in reason for reason in checked["trust"]["reasons"])


def test_a_failed_sample_counts_as_a_disagreement(tmp_path, fake_db):
    model = Model(sample_sqls=("DROP TABLE users", COUNT_SQL))  # the guard refuses the first
    client = client_for(model, settings_with(tmp_path, samples=2))
    answer_id = ask(client)["answer_id"]
    checked = client.post(f"/trust/{answer_id}").json()
    assert checked["trust"]["state"] == "check"
    assert checked["trust"]["agreement"] == pytest.approx(2 / 3)


def test_second_trust_post_returns_the_same_result_without_sampling(tmp_path, fake_db):
    model = Model()
    client = client_for(model, settings_with(tmp_path, samples=2))
    answer_id = ask(client)["answer_id"]
    first = client.post(f"/trust/{answer_id}").json()
    second = client.post(f"/trust/{answer_id}").json()
    assert first["trust"] == second["trust"]
    assert len(model.sample_calls) == 2


# unknown, evicted and expired ids ------------------------------------------------------------


def test_unknown_id_is_404_and_runs_nothing(tmp_path, fake_db):
    model = Model()
    client = client_for(model, settings_with(tmp_path, samples=2))
    response = client.post("/trust/0123456789abcdef0123456789abcdef")
    assert response.status_code == 404
    assert response.json()["detail"] == api_main.MSG_UNKNOWN_ANSWER
    assert model.sample_calls == []


def test_sql_sent_by_the_client_is_ignored(tmp_path, fake_db):
    model = Model()
    client = client_for(model, settings_with(tmp_path, samples=2))
    answer_id = ask(client)["answer_id"]
    response = client.post(f"/trust/{answer_id}", json={"sql": "DROP TABLE users"})
    assert response.status_code == 200
    assert "DROP" not in response.text


def test_lru_evicts_the_least_recently_used_answer(tmp_path, fake_db):
    store = PendingStore(max_entries=2)
    model = Model()
    client = client_for(model, settings_with(tmp_path, samples=2), store=store)
    first = ask(client)["answer_id"]
    second = ask(client)["answer_id"]
    assert client.post(f"/trust/{first}").status_code == 200  # first is now the most recent
    third = ask(client)["answer_id"]  # evicts second, the least recently used
    assert client.post(f"/trust/{second}").status_code == 404
    assert client.post(f"/trust/{first}").status_code == 200
    assert client.post(f"/trust/{third}").status_code == 200
    assert len(store) == 2


def _pending():
    answer = SimpleNamespace()  # only identity matters to the store
    return PendingAnswer(answer=answer, messages=[], flags=[])


def test_store_bounded_at_256_entries():
    store = PendingStore()
    ids = [store.put(_pending()) for _ in range(300)]
    assert len(store) == 256
    assert store.get(ids[0]) is None and store.get(ids[-1]) is not None


def test_store_expires_unused_entries_after_the_ttl():
    now = [0.0]
    store = PendingStore(ttl_s=60, clock=lambda: now[0])
    key = store.put(_pending())
    now[0] = 59.0
    assert store.get(key) is not None  # a use refreshes the time limit
    now[0] = 119.0
    assert store.get(key) is not None
    now[0] = 200.0
    assert store.get(key) is None
    assert len(store) == 0


def test_store_rejects_a_zero_size():
    with pytest.raises(ValueError):
        PendingStore(max_entries=0)


# PII and refusals ----------------------------------------------------------------------------


def test_pii_result_gets_no_answer_id_and_no_trust_run(tmp_path, fake_db):
    model = Model(greedy_sql=PII_SQL)
    store = PendingStore()
    client = client_for(model, settings_with(tmp_path, samples=2), store=store)
    payload = ask(client, "list customer emails")
    assert payload["ok"] is False and payload["rows"] == [] and PII_VALUE not in str(payload)
    assert payload["trust"]["state"] == "none"
    assert payload["answer_id"] is None
    assert len(store) == 0
    assert model.sample_calls == []


def test_pii_is_withheld_in_the_trust_payload_too(tmp_path, fake_db):
    model = Model()
    store = PendingStore()
    client = client_for(model, settings_with(tmp_path, samples=2), store=store)
    answer_id = ask(client)["answer_id"]
    # Simulate a stored answer whose result turned out to carry a personal-data column.
    entry = store.get(answer_id)
    entry.answer = replace(
        entry.answer, sql=PII_SQL, columns=["email"], rows=[[PII_VALUE]]
    )
    response = client.post(f"/trust/{answer_id}")
    body = response.json()
    assert body["ok"] is False
    assert body["error"] == api_main.MSG_PII
    assert body["trust"] == {"state": "none", "reasons": [api_main.MSG_PII], "agreement": None}
    assert PII_VALUE not in response.text


def test_refusal_gets_no_trust_run(tmp_path, fake_db):
    model = Model(text=REFUSAL_TEXT)
    store = PendingStore()
    client = client_for(model, settings_with(tmp_path, samples=2, refusal=True), store=store)
    payload = ask(client, "What is the server uptime?")
    assert payload["refused"] is True
    assert payload["trust"]["state"] == "none"
    assert payload["answer_id"] is None
    assert len(store) == 0
    assert model.sample_calls == []


def test_trust_samples_zero_keeps_the_one_step_answer(tmp_path, fake_db):
    model = Model()
    store = PendingStore()
    client = client_for(model, settings_with(tmp_path, samples=0), store=store)
    payload = ask(client)
    assert payload["trust"]["state"] == "check"
    assert payload["trust"]["agreement"] is None
    assert payload["answer_id"] is None
    assert len(store) == 0
    assert model.sample_calls == []
