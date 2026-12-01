"""view.refusal_text: the one line a refusal shows. Pure, no Streamlit."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
import view  # noqa: E402


def test_refusal_text_has_the_reason():
    text = view.refusal_text({"refused": True, "reason": "No table holds uptime."})
    assert text == "Cannot answer: No table holds uptime."


def test_no_refusal_gives_none():
    assert view.refusal_text({"refused": False, "ok": True}) is None
    assert view.refusal_text({}) is None


def test_blank_reason_still_says_cannot_answer():
    assert view.refusal_text({"refused": True, "reason": "  "}).startswith("Cannot answer")
