"""API hardening tests: no database or model server needed (Copilot.answer is faked)."""

import logging
import threading
import time
from types import SimpleNamespace

import api.main as api_main
import pytest
from fastapi.testclient import TestClient

from t2sql.generation.client import ModelServerError


@pytest.fixture
def make_client(monkeypatch):
    def build(answer):
        monkeypatch.setattr(api_main.Copilot, "answer", lambda self, q: answer(q))
        return TestClient(api_main.create_app(ask=lambda m: None), raise_server_exceptions=False)

    return build


@pytest.mark.parametrize("question", ["", "  ", "ab", "x" * 501])
def test_bad_question_is_rejected(make_client, question):
    client = make_client(lambda q: {"ok": True})
    assert client.post("/ask", json={"question": question}).status_code == 422


def test_model_down_gives_503_without_url(make_client):
    def boom(q):
        raise ModelServerError("model server request failed: http://127.0.0.1:8080 refused")

    response = make_client(boom).post("/ask", json={"question": "how many users?"})
    assert response.status_code == 503
    assert "127.0.0.1" not in response.text


def test_unexpected_error_is_generic_json_without_secrets(make_client, caplog):
    def boom(q):
        raise RuntimeError("postgresql://ro_user:s3cretpw@127.0.0.1:5432/saas failed")

    with caplog.at_level(logging.ERROR):
        response = make_client(boom).post("/ask", json={"question": "how many users?"})
    assert response.status_code == 500
    assert response.json() == {"detail": api_main.MSG_INTERNAL}
    assert "s3cretpw" not in response.text
    assert "s3cretpw" not in caplog.text


def test_pii_column_in_result_is_refused(make_client):
    payload = {"ok": True, "columns": ["Email"], "rows": [["a@b.c"]], "sql": "x", "error": None}
    response = make_client(lambda q: payload).post("/ask", json={"question": "list contacts"})
    body = response.json()
    assert body["ok"] is False and body["rows"] == [] and "a@b.c" not in response.text


def test_request_log_has_no_question_text(make_client, caplog):
    client = make_client(lambda q: {"ok": True, "columns": [], "rows": []})
    with caplog.at_level(logging.INFO, logger="api"):
        client.post("/ask", json={"question": "topsecretquestion here"})
    assert "POST /ask" in caplog.text and "topsecretquestion" not in caplog.text


class _FakeConn:
    def rollback(self) -> None:
        return None


def _slow_copilot(monkeypatch, release: threading.Event, started: threading.Event):
    """Make /ask block inside answer_question (holding the lock) until `release` is set."""
    monkeypatch.setattr(api_main.Copilot, "_open", lambda self: _FakeConn())
    monkeypatch.setattr(api_main.Copilot, "db_ok", lambda self: True)
    monkeypatch.setattr(api_main, "_model_ok", lambda base_url: True)

    def long_model_call(*args, **kwargs):
        started.set()
        release.wait(timeout=10)
        return object()

    monkeypatch.setattr(api_main, "answer_question", long_model_call)
    monkeypatch.setattr(api_main, "answer_to_json", lambda result: {"ok": True, "rows": []})


def test_health_does_not_block_behind_a_long_question(monkeypatch):
    release, started = threading.Event(), threading.Event()
    _slow_copilot(monkeypatch, release, started)
    client = TestClient(api_main.create_app(ask=lambda m: None), raise_server_exceptions=False)
    asker = threading.Thread(
        target=lambda: client.post("/ask", json={"question": "how many users?"}), daemon=True
    )
    try:
        asker.start()
        assert started.wait(timeout=5), "the question never reached the model call"
        began = time.perf_counter()
        response = client.get("/health")
        assert response.status_code == 200
        assert time.perf_counter() - began < 2.0
    finally:
        release.set()
        asker.join(timeout=5)


def test_startup_and_shutdown_give_up_on_a_held_lock(monkeypatch):
    monkeypatch.setattr(api_main, "LOCK_WAIT_S", 0.2)
    copilot = api_main.Copilot(SimpleNamespace(ro_dsn="postgresql://x@127.0.0.1/none"), ask=None)
    holder_release = threading.Event()
    holder = threading.Thread(
        target=lambda: (copilot.lock.acquire(), holder_release.wait(10), copilot.lock.release()),
        daemon=True,
    )
    holder.start()
    time.sleep(0.05)  # let the holder take the lock
    try:
        began = time.perf_counter()
        copilot.startup()
        copilot.shutdown()
        assert time.perf_counter() - began < 2.0
    finally:
        holder_release.set()
        holder.join(timeout=5)
