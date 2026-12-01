"""'What this query does' lines: the pure view rule and the Streamlit SQL tab that shows them."""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
import view  # noqa: E402

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

PAGE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
LINES = ["Reads organizations.", "Returns the count of rows."]


def test_explanation_lines_default_to_empty():
    assert view.explanation_lines({}) == []
    assert view.explanation_lines({"explanation": None}) == []


def test_explanation_lines_drop_blank_entries():
    assert view.explanation_lines({"explanation": LINES + ["  "]}) == LINES


def reply(body):
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = body
    return r


ANSWER = {"ok": True, "question": "q", "sql": "SELECT count(*) FROM organizations",
          "columns": ["customers"], "rows": [[150]], "truncated": False,
          "tables_used": ["organizations"], "assumptions": [], "attempts": 1,
          "fallback": False, "prerepaired": False, "seconds": 3.2, "error": None,
          "trust": {"state": "check", "reasons": [], "agreement": None},
          "explanation": LINES}
HEALTH = {"status": "ok", "db": True, "model": True}


def test_sql_tab_shows_what_this_query_does():
    def get(*a, **k):
        return reply(HEALTH)

    def post(*a, **k):
        return reply(ANSWER)

    with patch("requests.get", side_effect=get), patch("requests.post", side_effect=post):
        at = AppTest.from_file(PAGE, default_timeout=20).run()
        at.text_input[0].set_value("How many customers are there?")
        next(b for b in at.button if b.label == "Ask").click()
        at.run()
    assert not at.exception
    assert any("What this query does" in m.value for m in at.markdown)
    assert any("Reads organizations." in m.value for m in at.markdown)
