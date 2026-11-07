"""Run the real Streamlit page headlessly (streamlit.testing) with the HTTP calls faked."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

PAGE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")


def reply(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    return r


ANSWER = {"ok": True, "question": "q", "sql": "SELECT count(*) FROM organizations",
          "columns": ["customers"], "rows": [[150]], "truncated": False,
          "tables_used": ["organizations"], "assumptions": ["Customer = organization"],
          "attempts": 1, "fallback": False, "prerepaired": False, "seconds": 3.2, "error": None}
HEALTH = {"status": "ok", "db": True, "model": True}


def run(get, post, *, typed=None):
    with patch("requests.get", side_effect=get), patch("requests.post", side_effect=post):
        at = AppTest.from_file(PAGE, default_timeout=20).run()
        if typed is not None:
            at.text_input[0].set_value(typed)
            next(b for b in at.button if b.label == "Ask").click()
            at.run()
        return at


def test_first_load_shows_hint_and_no_error():
    at = run(lambda *a, **k: reply(body=HEALTH), lambda *a, **k: reply(body=ANSWER))
    assert not at.exception
    assert any("Pick an example" in i.value for i in at.info)


def test_scalar_answer_is_a_metric_with_assumptions():
    sent = []

    def post(*a, **k):
        sent.append(k["json"]["question"])
        return reply(body=ANSWER)

    at = run(lambda *a, **k: reply(body=HEALTH), post, typed="  How many customers do we have? ")
    assert sent == ["How many customers do we have?"]  # trimmed, sent once
    assert not at.exception
    assert at.metric[0].label == "Customers" and at.metric[0].value == "150"
    assert any("Customer = organization" in m.value for m in at.markdown)
    assert len(at.session_state["history"]) == 1


def test_api_down_shows_start_hint():
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError()

    at = run(boom, boom, typed="How many customers do we have?")
    assert not at.exception
    assert any("Cannot reach the API" in e.value for e in at.error)


def test_empty_question_warns_and_does_not_call_api():
    calls = []
    at = run(lambda *a, **k: reply(body=HEALTH), lambda *a, **k: calls.append(1), typed="   ")
    assert any("Type a question" in w.value for w in at.warning)
    assert not calls


TABLE = {**ANSWER, "columns": ["plan", "orgs"], "rows": [["pro", 64], ["starter", 38]],
         "attempts": 2}


def test_table_answer_has_dataframe_download_and_details():
    at = run(lambda *a, **k: reply(body=HEALTH), lambda *a, **k: reply(body=TABLE),
             typed="Which plan has the most customers?")
    assert not at.exception
    assert len(at.dataframe) == 1 and not at.metric
    assert any("repair" in m.value for m in at.markdown)  # attempts=2 is disclosed


def test_link_question_runs_once_and_history_click_does_not_call_api():
    posts = []

    def post(*a, **k):
        posts.append(k["json"]["question"])
        return reply(body=ANSWER)

    with patch("requests.get", side_effect=lambda *a, **k: reply(body=HEALTH)), \
         patch("requests.post", side_effect=post):
        at = AppTest.from_file(PAGE, default_timeout=20)
        at.query_params["q"] = "Count the organizations please"
        at.run()
        assert posts == ["Count the organizations please"]
        next(b for b in at.button if b.label == "Count the organizations please").click()
        at.run()
        assert len(posts) == 1  # re-showing history or rerunning never re-asks
