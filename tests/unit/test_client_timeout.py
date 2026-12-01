"""LLM request timeouts and the API lock: a hung model server must never hold the API forever.

The "slow server" is a real socket on 127.0.0.1 that accepts connections and never answers.
"""

import socket
import threading
import time
from datetime import UTC, datetime

import api.main as api_main
import pytest
from api.main import Copilot, create_app
from fastapi.testclient import TestClient

from t2sql.core.config import Settings
from t2sql.generation.client import ModelServerError, chat


@pytest.fixture
def slow_server():
    """Accept TCP connections, read nothing, answer nothing, until the test ends."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    stop = threading.Event()
    held: list[socket.socket] = []

    def accept_forever() -> None:
        listener.settimeout(0.1)
        while not stop.is_set():
            try:
                held.append(listener.accept()[0])
            except OSError:
                continue

    thread = threading.Thread(target=accept_forever, daemon=True)
    thread.start()
    port = listener.getsockname()[1]
    yield f"http://127.0.0.1:{port}/v1"
    stop.set()
    thread.join(timeout=2)
    for sock in held:
        sock.close()
    listener.close()


def _settings(base_url: str, read_timeout: float = 0.5) -> Settings:
    return Settings(
        db_host="127.0.0.1",
        db_port=1,
        db_name="unused",
        ro_user="unused",
        ro_password="",
        admin_user="unused",
        admin_password="",
        llm_base_url=base_url,
        ref_now=datetime(2026, 11, 5, 12, tzinfo=UTC),
        llm_read_timeout_s=read_timeout,
    )


class FakeConn:
    def rollback(self) -> None:
        pass


@pytest.fixture
def no_db(monkeypatch):
    """Skip PostgreSQL: the API still runs its own lock, error mapping and access log."""
    monkeypatch.setattr(Copilot, "_open", lambda self: FakeConn())
    monkeypatch.setattr(api_main, "answer_to_json", lambda result: {"ok": True, "rows": []})


def test_chat_times_out_against_slow_server(slow_server):
    started = time.perf_counter()
    with pytest.raises(ModelServerError):
        chat(slow_server, [{"role": "user", "content": "hi"}], timeout_s=0.5)
    assert time.perf_counter() - started < 3.0


def test_chat_connect_timeout_is_separate(monkeypatch):
    """A black-holed address must fail on the connect timeout, not wait for the read timeout."""
    seen: dict[str, float] = {}
    import http.client

    class Probe(http.client.HTTPConnection):
        def __init__(self, *args, **kwargs):
            seen["connect"] = kwargs.get("timeout")
            super().__init__(*args, **kwargs)

        def connect(self):
            seen["connect_called"] = True
            raise TimeoutError("simulated connect timeout")

    monkeypatch.setattr(http.client, "HTTPConnection", Probe)
    with pytest.raises(ModelServerError):
        chat("http://127.0.0.1:9/v1", [{"role": "user", "content": "hi"}], timeout_s=60)
    assert seen["connect"] == 3.0
    assert seen["connect_called"]


def test_api_returns_503_within_read_timeout(monkeypatch, slow_server, no_db):
    # Run the real chat() call (through the default ask) but skip the pipeline's DB work.
    monkeypatch.setattr(
        api_main, "answer_question", lambda q, **kw: kw["ask"]([{"role": "user", "content": q}])
    )
    app = create_app(settings=_settings(slow_server, read_timeout=0.5))
    started = time.perf_counter()
    with TestClient(app) as client:
        response = client.post("/ask", json={"question": "how many customers are there"})
    assert response.status_code == 503
    assert response.json()["detail"] == api_main.MSG_NO_MODEL
    assert time.perf_counter() - started < 5.0


def test_second_concurrent_request_gets_busy(monkeypatch, no_db):
    # /ask waits ASK_WAIT_S for the lock (entry 053), so the short wait is passed to create_app.
    entered = threading.Event()
    release = threading.Event()

    def blocking_answer(question, **kwargs):
        entered.set()
        release.wait(timeout=10)
        return object()

    monkeypatch.setattr(api_main, "answer_question", blocking_answer)
    app = create_app(
        ask=lambda msgs: None,
        settings=_settings("http://127.0.0.1:9/v1"),
        ask_wait_s=0.2,
    )
    client = TestClient(app)
    first: dict = {}
    worker = threading.Thread(
        target=lambda: first.update(r=client.post("/ask", json={"question": "first question"}))
    )
    worker.start()
    try:
        assert entered.wait(timeout=5)
        second = client.post("/ask", json={"question": "second question"})
        assert second.status_code == 503
        assert second.json()["detail"] == api_main.MSG_BUSY
        assert second.headers["Retry-After"] == "5"
    finally:
        release.set()
        worker.join(timeout=10)
    assert first["r"].status_code == 200


@pytest.mark.parametrize("failure", [ModelServerError("down"), RuntimeError("boom")])
def test_lock_released_after_failure(monkeypatch, no_db, failure):
    monkeypatch.setattr(api_main, "LOCK_WAIT_S", 0.2)
    calls = {"n": 0}

    def flaky_answer(question, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise failure
        return object()

    monkeypatch.setattr(api_main, "answer_question", flaky_answer)
    app = create_app(ask=lambda msgs: None, settings=_settings("http://127.0.0.1:9/v1"))
    client = TestClient(app, raise_server_exceptions=False)
    first = client.post("/ask", json={"question": "first question"})
    assert first.status_code in (500, 503)
    # If the failed request had leaked the lock, this would be 503 "busy" after 0.2 s.
    second = client.post("/ask", json={"question": "second question"})
    assert second.status_code == 200
