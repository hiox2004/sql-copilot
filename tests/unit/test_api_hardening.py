"""API hardening tests: no database or model server needed (Copilot.answer is faked)."""

import logging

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
