"""The trust UI on the Streamlit page: badge, clarification box, thumbs votes. HTTP is faked.

The fake is installed with monkeypatch for the whole test, because every button click reruns the
script and must keep reaching the fake (not the network).
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

PAGE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
HEALTH = {"status": "ok", "db": True, "model": True}
BASE = {"ok": True, "question": "q", "sql": "SELECT count(*) FROM organizations",
        "columns": ["customers"], "rows": [[150]], "truncated": False,
        "tables_used": ["organizations"], "assumptions": [], "attempts": 1, "fallback": False,
        "prerepaired": False, "seconds": 3.2, "error": None, "examples_used": 3,
        "clarification": None, "sample_seconds": 0.0,
        "trust": {"state": "check", "reasons": [], "agreement": None}}
CHECK = {**BASE, "trust": {"state": "check", "reasons": ["Only 50% of the sampled answers agree."],
                           "agreement": 0.5}}
CONFIDENT = {**BASE, "trust": {"state": "confident", "reasons": [
    "All sampled answers agree and no checks were raised."], "agreement": 1.0}}
CLARIFY = {**BASE, "ok": False, "sql": None, "rows": [], "columns": [], "attempts": 0,
           "error": None, "clarification": "By 'recent', do you mean the last 7 days?",
           "trust": {"state": "none", "reasons": ["The question has a vague word."],
                     "agreement": None}}


def reply(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    return r


@pytest.fixture
def api(monkeypatch):
    """Install the fake API for the rest of the test. Returns a function that sets the answer."""

    def install(answer, feedback_status=200, sent=None):
        def post(url, **kwargs):
            if sent is not None:
                sent.append((url, kwargs.get("json")))
            if url.endswith("/feedback"):
                return reply(feedback_status, {"ok": True, "id": "x"})
            return reply(body=answer)

        monkeypatch.setattr(requests, "get", lambda *a, **k: reply(body=HEALTH))
        monkeypatch.setattr(requests, "post", post)

    return install


def ask_in_page(typed="How many customers do we have?"):
    at = AppTest.from_file(PAGE, default_timeout=20).run()
    at.text_input[0].set_value(typed)
    next(b for b in at.button if b.label == "Ask").click()
    at.run()
    return at


def button(at, label):
    return next(b for b in at.button if b.label == label)


def markdown_text(at):
    return "\n".join(m.value for m in at.markdown)


def test_check_badge_and_sentence_show_on_the_answer(api):
    api(CHECK)
    at = ask_in_page()
    assert not at.exception
    assert "Check this" in markdown_text(at)
    assert any("different answers when asked again" in c.value for c in at.caption)


def test_confident_badge_shows(api):
    api(CONFIDENT)
    at = ask_in_page()
    assert not at.exception
    assert "Confident" in markdown_text(at)


def test_clarification_box_resends_the_question_with_the_typed_answer(api):
    sent = []
    api(CLARIFY, sent=sent)
    at = ask_in_page("How many customers were active recently?")
    assert not at.exception
    assert any("By 'recent'" in m.value for m in at.markdown)
    at.text_input(key="clar-text-1").set_value("last 30 days")
    button(at, "Use this answer as a clarification").click()
    at.run()
    asks = [body["question"] for url, body in sent if url.endswith("/ask")]
    assert asks[-1] == "How many customers were active recently? last 30 days"


def test_clarification_with_no_typed_answer_warns_and_does_not_ask_again(api):
    sent = []
    api(CLARIFY, sent=sent)
    at = ask_in_page("How many customers were active recently?")
    before = len([1 for url, _ in sent if url.endswith("/ask")])
    button(at, "Use this answer as a clarification").click()
    at.run()
    assert any("Type your answer first" in w.value for w in at.warning)
    assert len([1 for url, _ in sent if url.endswith("/ask")]) == before


def test_thumbs_up_posts_an_up_vote_and_thanks(api):
    sent = []
    api(CHECK, sent=sent)
    at = ask_in_page()
    button(at, "Helpful").click()
    at.run()
    votes = [body for url, body in sent if url.endswith("/feedback")]
    assert votes == [{"question": "How many customers do we have?",
                      "sql": "SELECT count(*) FROM organizations", "verdict": "up"}]
    assert any("Thanks" in c.value for c in at.caption)


def test_thumbs_down_opens_the_fix_box_and_sends_the_fix_and_comment(api):
    sent = []
    api(CHECK, sent=sent)
    at = ask_in_page()
    button(at, "Not helpful").click()
    at.run()
    assert any(e.label.startswith("What was wrong") for e in at.expander)
    at.text_area(key="fb-sql-1").set_value("SELECT count(*) FROM organizations WHERE id > 0")
    at.text_input(key="fb-comment-1").set_value("counts all rows")
    button(at, "Send feedback").click()
    at.run()
    votes = [body for url, body in sent if url.endswith("/feedback")]
    assert votes[-1]["verdict"] == "down"
    assert votes[-1]["corrected_sql"] == "SELECT count(*) FROM organizations WHERE id > 0"
    assert votes[-1]["comment"] == "counts all rows"


def test_failed_vote_shows_a_warning_not_thanks(api):
    api(CHECK, feedback_status=503)
    at = ask_in_page()
    button(at, "Helpful").click()
    at.run()
    assert any("Could not send feedback" in w.value for w in at.warning)
    assert not any("Thanks" in c.value for c in at.caption)


def test_no_vote_buttons_when_no_sql_was_produced(api):
    api({**CLARIFY, "clarification": None, "error": "Could not produce a safe, valid query: x"})
    at = ask_in_page()
    assert not any(b.label == "Helpful" for b in at.button)
