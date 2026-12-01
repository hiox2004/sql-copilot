"""The honest trust badge: 'Samples agree' wording, its caption, the disagreement reason, the
footer, and the order on the Answer tab (assumptions and explanation before the rows)."""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
import view  # noqa: E402

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

PAGE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
HEALTH = {"status": "ok", "db": True, "model": True}
LINES = ["Reads organizations.", "Counts the rows per plan."]
ASSUMPTIONS = ["Customer means organization."]
TABLE = {"ok": True, "question": "q", "sql": "SELECT plan, count(*) FROM organizations",
         "columns": ["plan", "count"], "rows": [["pro", 3], ["free", 7]], "truncated": False,
         "tables_used": ["organizations"], "assumptions": ASSUMPTIONS, "attempts": 1,
         "fallback": False, "prerepaired": False, "seconds": 3.2, "error": None,
         "examples_used": 3, "clarification": None, "explanation": LINES,
         "trust": {"state": "confident", "reasons": [], "agreement": 1.0}}


def reply(body):
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = body
    return r


def run_page(answer):
    def get(*a, **k):
        return reply(HEALTH)

    def post(*a, **k):
        return reply(answer)

    with patch("requests.get", side_effect=get), patch("requests.post", side_effect=post):
        at = AppTest.from_file(PAGE, default_timeout=20).run()
        at.text_input[0].set_value("How many customers per plan?")
        next(b for b in at.button if b.label == "Ask").click()
        at.run()
    return at


def in_order(at):
    """Every rendered markdown or table element on the page, in the order it is drawn."""
    seen = []

    def walk(node):
        for child in getattr(node, "children", {}).values():
            kind = getattr(child, "type", "")
            if kind == "markdown":
                seen.append(("text", child.value))
            elif "data_frame" in kind or kind == "dataframe":
                seen.append(("table", None))
            walk(child)

    walk(at.main)
    return seen


def test_confident_answer_shows_samples_agree_and_the_caption():
    at = run_page(TABLE)
    assert not at.exception
    assert any("Samples agree" in m.value for m in at.markdown)
    assert any(c.value == view.CONFIDENT_CAPTION for c in at.caption)
    assert "good sign on everyday questions" in view.CONFIDENT_CAPTION
    assert "Check the SQL and the explanation." in view.CONFIDENT_CAPTION


def test_caption_is_only_for_confident_answers():
    check = {**TABLE, "trust": {"state": "check", "reasons": [], "agreement": 0.5}}
    at = run_page(check)
    assert not any(c.value == view.CONFIDENT_CAPTION for c in at.caption)
    assert not any("Samples agree" in m.value for m in at.markdown)


def test_check_sentence_says_why_when_samples_disagreed():
    check = {**TABLE, "trust": {"state": "check", "reasons": ["Only 50% of the sampled answers "
                                                               "agree."], "agreement": 0.5}}
    at = run_page(check)
    assert any(c.value == view.DISAGREED_SENTENCE for c in at.caption)
    assert view.DISAGREED_SENTENCE.startswith("Samples disagreed")


def test_footer_is_on_the_page():
    at = run_page(TABLE)
    assert view.FOOTER_TEXT == "Read-only. Answers can be wrong; verify important numbers."
    assert any(c.value == view.FOOTER_TEXT for c in at.caption)


def test_assumptions_and_explanation_come_before_the_table():
    at = run_page(TABLE)
    assert not at.exception
    order = in_order(at)
    kinds = [kind for kind, _ in order]
    text = [value or "" for _, value in order]
    table_at = kinds.index("table")
    assumptions_at = next(i for i, t in enumerate(text) if "Assumptions the model made" in t)
    explanation_at = next(i for i, t in enumerate(text) if "What this query does" in t)
    assert assumptions_at < table_at
    assert explanation_at < table_at
    assert any("Customer means organization." in t for t in text[assumptions_at:table_at])
    assert any("Counts the rows per plan." in t for t in text[explanation_at:table_at])
