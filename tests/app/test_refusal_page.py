"""The Streamlit page shows a refusal as a 'Cannot answer' panel: no table, no SQL, nothing run.

HTTP is faked, the same way as the other headless page tests.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

PAGE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
HEALTH = {"status": "ok", "db": True, "model": True}
REFUSED = {
    "ok": False,
    "question": "q",
    "sql": None,
    "columns": [],
    "rows": [],
    "truncated": False,
    "tables_used": [],
    "assumptions": [],
    "attempts": 0,
    "fallback": False,
    "prerepaired": False,
    "seconds": 1.0,
    "error": None,
    "examples_used": 0,
    "clarification": None,
    "sample_seconds": 0.0,
    "refused": True,
    "reason": "No table holds server uptime.",
    "trust": {"state": "none", "reasons": [], "agreement": None},
}


def reply(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    return r


@pytest.fixture
def api(monkeypatch):
    def install(answer):
        def post(url, **kwargs):
            return reply(body=answer)

        monkeypatch.setattr(requests, "get", lambda *a, **k: reply(body=HEALTH))
        monkeypatch.setattr(requests, "post", post)

    return install


def ask_in_page(typed="What is the server uptime?"):
    at = AppTest.from_file(PAGE, default_timeout=20).run()
    at.text_input[0].set_value(typed)
    next(b for b in at.button if b.label == "Ask").click()
    at.run()
    return at


def test_refusal_shows_cannot_answer_panel(api):
    api(REFUSED)
    at = ask_in_page()
    assert not at.exception
    warnings = [w.value for w in at.warning]
    assert "Cannot answer: No table holds server uptime." in warnings


def test_refusal_shows_no_table_and_no_sql(api):
    api(REFUSED)
    at = ask_in_page()
    assert not at.exception
    assert len(at.dataframe) == 0
    assert len(at.metric) == 0
    assert len(at.code) == 0  # the SQL tab is not built for a refusal
    assert any("No SQL was written or run" in c.value for c in at.caption)


def test_refusal_has_no_feedback_buttons(api):
    api(REFUSED)
    at = ask_in_page()
    labels = [b.label for b in at.button]
    assert "Helpful" not in labels and "Not helpful" not in labels
