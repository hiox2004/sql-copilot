"""The two-step trust flow on the Streamlit page: /ask shows 'Checking...', then /trust upgrades it.

HTTP is faked per URL, so no API or model server is needed. The view helpers are tested directly.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
import view  # noqa: E402

PAGE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
HEALTH = {"status": "ok", "db": True, "model": True}
BASE = {"ok": True, "question": "q", "sql": "SELECT count(*) FROM organizations",
        "columns": ["customers"], "rows": [[150]], "truncated": False,
        "tables_used": ["organizations"], "assumptions": [], "attempts": 1, "fallback": False,
        "prerepaired": False, "seconds": 3.2, "error": None, "examples_used": 3,
        "clarification": None, "sample_seconds": 0.0, "refused": False, "reason": None,
        "answer_id": "a1b2c3"}
CHECKING = {**BASE, "trust": {"state": "checking", "reasons": [], "agreement": None}}
CONFIDENT = {"answer_id": "a1b2c3", "ok": True, "error": None, "sample_seconds": 4.1,
             "trust": {"state": "confident", "reasons": [
                 "All sampled answers agree and no checks were raised."], "agreement": 1.0}}
WITHHELD = {"answer_id": "a1b2c3", "ok": False, "error": "withheld", "sample_seconds": 4.1,
            "trust": {"state": "none", "reasons": ["withheld"], "agreement": None}}


def reply(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    return r


@pytest.fixture
def api(monkeypatch):
    """Fake API: /ask returns CHECKING; /trust returns `trust_reply` (or raises)."""
    calls = []

    def install(trust_reply, trust_status=200):
        def post(url, **kwargs):
            calls.append(url)
            if url.endswith("/ask"):
                return reply(body=CHECKING)
            if "/trust/" in url:
                if isinstance(trust_reply, Exception):
                    raise trust_reply
                return reply(trust_status, trust_reply)
            return reply(body={"ok": True})

        monkeypatch.setattr(requests, "get", lambda *a, **k: reply(body=HEALTH))
        monkeypatch.setattr(requests, "post", post)
        return calls

    return install


def ask_in_page():
    at = AppTest.from_file(PAGE, default_timeout=20).run()
    at.text_input[0].set_value("How many customers do we have?")
    next(b for b in at.button if b.label == "Ask").click()
    at.run()
    return at


def markdown_text(at):
    return "\n".join(m.value for m in at.markdown)


def test_checking_is_upgraded_to_confident_after_trust(api):
    calls = api(CONFIDENT)
    at = ask_in_page()
    assert not at.exception
    assert calls[0].endswith("/ask")
    assert calls[1].endswith("/trust/a1b2c3")
    assert "Samples agree" in markdown_text(at)
    assert "Checking..." not in markdown_text(at)


def test_trust_failure_shows_check_never_confident(api):
    api(None, trust_status=500)
    at = ask_in_page()
    assert not at.exception
    assert "Check this" in markdown_text(at)
    assert "Samples agree" not in markdown_text(at)
    assert any("could not be run" in c.value for c in at.caption)


def test_connection_error_on_trust_shows_check(api):
    api(requests.ConnectionError("down"))
    at = ask_in_page()
    assert not at.exception
    assert "Check this" in markdown_text(at)


def test_withheld_trust_reply_hides_the_rows_and_sql(api):
    api(WITHHELD)
    at = ask_in_page()
    assert not at.exception
    assert "Could not answer" in markdown_text(at)
    assert not any(c.value == "SELECT count(*) FROM organizations" for c in at.code)


def test_checking_sentence_before_the_upgrade():
    result = {**BASE, "trust": {"state": "checking", "reasons": [], "agreement": None}}
    shown = view.trust_view(result)
    assert (shown["label"], shown["colour"]) == ("Checking...", "blue")
    assert shown["sentence"] == view.CHECKING_SENTENCE


def test_is_checking_needs_both_state_and_id():
    assert view.is_checking(CHECKING)
    assert not view.is_checking({**CHECKING, "answer_id": None})
    assert not view.is_checking({**CHECKING, "trust": {"state": "check", "reasons": []}})


def test_with_trust_merges_the_final_block_and_timing():
    merged = view.with_trust(CHECKING, CONFIDENT)
    assert merged["trust"]["state"] == "confident"
    assert merged["sample_seconds"] == 4.1
    assert merged["answer_id"] is None and merged["rows"] == [[150]]


def test_with_trust_failure_keeps_check_and_a_plain_reason():
    merged = view.with_trust(CHECKING, None)
    assert merged["trust"]["state"] == "check"
    assert merged["trust"]["agreement"] is None
    assert view.CANNOT_RUN_SENTENCE in merged["trust"]["reasons"]
    assert view.trust_view(merged)["sentence"] == view.CANNOT_RUN_SENTENCE


def test_with_trust_withheld_drops_rows_and_sql():
    merged = view.with_trust(CHECKING, WITHHELD)
    assert merged["ok"] is False and merged["rows"] == [] and merged["columns"] == []
    assert merged["sql"] is None
    assert merged["error"] == "withheld"
