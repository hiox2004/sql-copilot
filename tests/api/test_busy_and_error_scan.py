"""L3: a question waits for a running trust run instead of getting 503 at once.
L5: the database error text is scanned for pii names and values, like the result is.

Fakes only (Model and fixtures from test_trust_flow): a slow sampler and a fake connection.
"""

import threading
import time

import pytest
from api.main import create_app
from api.pending import PendingStore
from fastapi.testclient import TestClient
from test_trust_flow import COUNT_SQL, QUESTION, Model, fake_db, settings_with  # noqa: F401

from api import main as api_main
from t2sql.core.config import REPO_ROOT
from t2sql.core.profile import load_profile
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.retrieval.example_service import ExampleService


class SlowModel(Model):
    """A sampler that takes `delay_s` per call and signals when the first sample has started."""

    def __init__(self, delay_s: float, samples: int) -> None:
        super().__init__(sample_sqls=(COUNT_SQL,) * samples)
        self.delay_s = delay_s
        self.started = threading.Event()

    def sample(self, messages, temperature):
        self.started.set()
        time.sleep(self.delay_s)
        return super().sample(messages, temperature)


def slow_client(tmp_path, *, samples: int, delay_s: float, ask_wait_s: float):
    model = SlowModel(delay_s, samples)
    store = PendingStore()
    app = create_app(
        ask=model.ask,
        settings=settings_with(tmp_path, samples=samples),
        examples=ExampleService([], selector="lexical", k=0),
        sample=model.sample,
        pending=store,
        ask_wait_s=ask_wait_s,
    )
    return TestClient(app), model  # no `with`: the start-up hook would try to reach a database


def greedy_id(client) -> str:
    payload = client.post("/ask", json={"question": QUESTION}).json()
    assert payload["answer_id"], payload
    return payload["answer_id"]


# L3: /ask during a trust run -----------------------------------------------------------------


def test_ask_sent_during_a_trust_run_is_answered_after_it(tmp_path, fake_db):  # noqa: F811
    client, model = slow_client(tmp_path, samples=3, delay_s=0.6, ask_wait_s=10.0)
    answer_id = greedy_id(client)
    trust_reply = {}
    runner = threading.Thread(
        target=lambda: trust_reply.update(r=client.post(f"/trust/{answer_id}")), daemon=True
    )
    runner.start()
    try:
        assert model.started.wait(5), "the trust run never started"
        began = time.perf_counter()
        response = client.post("/ask", json={"question": QUESTION})
        waited = time.perf_counter() - began
    finally:
        runner.join(timeout=10)
    assert response.status_code == 200, response.text
    assert waited > 0.3  # it really waited for the run instead of answering at once
    assert trust_reply["r"].json()["trust"]["state"] == "confident"


def test_ask_gets_503_when_the_trust_run_outlasts_its_wait(tmp_path, fake_db):  # noqa: F811
    client, model = slow_client(tmp_path, samples=3, delay_s=0.6, ask_wait_s=0.1)
    answer_id = greedy_id(client)
    runner = threading.Thread(target=lambda: client.post(f"/trust/{answer_id}"), daemon=True)
    runner.start()
    try:
        assert model.started.wait(5)
        response = client.post("/ask", json={"question": QUESTION})
    finally:
        runner.join(timeout=10)
    assert response.status_code == 503
    assert response.json()["detail"] == api_main.MSG_BUSY
    assert response.headers["Retry-After"] == "5"


def test_two_trust_posts_for_one_answer_sample_once(tmp_path, fake_db):  # noqa: F811
    client, model = slow_client(tmp_path, samples=2, delay_s=0.2, ask_wait_s=10.0)
    answer_id = greedy_id(client)
    replies: list = []
    threads = [
        threading.Thread(target=lambda: replies.append(client.post(f"/trust/{answer_id}")))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(replies) == 2 and all(r.status_code == 200 for r in replies)
    assert replies[0].json()["trust"] == replies[1].json()["trust"]
    assert len(model.sample_calls) == 2  # the second POST waited, then read the stored result


def test_default_ask_wait_is_thirty_seconds():
    assert api_main.ASK_WAIT_S == 30.0


# L5: the error text is scanned ---------------------------------------------------------------


@pytest.fixture(scope="module")
def saas():
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    return load_dictionary(REPO_ROOT / profile.dictionary), get_dialect(profile.dialect)


def _withheld(error: str, saas):
    dictionary, dialect = saas
    payload = {"ok": False, "columns": [], "rows": [], "sql": None, "error": error,
               "trust": {"state": "none"}, "explanation": []}
    return api_main._withhold_pii(payload, dictionary, dialect)["error"]


@pytest.mark.parametrize(
    "error",
    [
        'column "email" does not exist',  # a pii column name echoed by the server
        'column users.email does not exist',  # qualified name
        'invalid input syntax for type integer: "a@b.c"',  # a value (an email address)
        'value "4111111111111111" is out of range',  # a long digit run (card, phone)
    ],
)
def test_error_echoing_pii_is_replaced(error, saas):
    assert _withheld(error, saas) == api_main.MSG_PII_ERROR


def test_harmless_error_text_is_kept(saas):
    error = 'syntax error at or near "FROM"'
    assert _withheld(error, saas) == error


def test_error_word_that_only_contains_a_pii_name_is_kept(saas):
    error = 'relation "emails_sent" does not exist'  # whole identifiers only
    assert _withheld(error, saas) == error


def test_withheld_error_does_not_leak_into_the_payload(saas):
    dictionary, dialect = saas
    payload = {"ok": False, "columns": [], "rows": [], "sql": None,
               "error": 'column "email" does not exist', "trust": {"state": "none"},
               "explanation": []}
    body = str(api_main._withhold_pii(payload, dictionary, dialect))
    assert "email" not in body
