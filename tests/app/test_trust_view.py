"""Pure display rules for the trust badge, the clarification and the Details lines."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
import view  # noqa: E402


def result(**kw):
    base = {"ok": True, "columns": ["n"], "rows": [[150]], "truncated": False, "assumptions": [],
            "tables_used": ["organizations"], "attempts": 1, "seconds": 2.0, "sql": "SELECT 1",
            "error": None, "fallback": False, "prerepaired": False, "examples_used": 3,
            "clarification": None, "trust": {"state": "check", "reasons": [], "agreement": None}}
    return {**base, **kw}


def test_badge_labels_and_colours_for_each_state():
    assert view.trust_view(result(trust={"state": "confident", "reasons": [], "agreement": 1.0})) \
        == {"state": "confident", "label": "Samples agree", "colour": "green",
            "sentence": "All sampled answers agree and no checks were raised.",
            "caption": view.CONFIDENT_CAPTION, "reasons": []}
    check = view.trust_view(result(trust={"state": "check", "reasons": [], "agreement": None}))
    assert (check["label"], check["colour"]) == ("Check this", "orange")
    none = view.trust_view(
        result(ok=False, trust={"state": "none", "reasons": ["No SQL."], "agreement": None})
    )
    assert (none["label"], none["colour"]) == ("Could not answer", "gray")


def test_disagreement_sentence_when_no_flag_fired():
    shown = view.trust_view(result(trust={
        "state": "check", "reasons": ["Only 50% of the sampled answers agree."], "agreement": 0.5}))
    assert shown["sentence"] == view.DISAGREED_SENTENCE


def test_a_flag_reason_beats_the_disagreement_sentence():
    shown = view.trust_view(result(trust={
        "state": "check",
        "reasons": ["A money column is in cents, but the definition is dollars.",
                    "Only 50% of the sampled answers agree."],
        "agreement": 0.5}))
    assert shown["sentence"] == "A money column is in cents, but the definition is dollars."


def test_not_measured_sentence():
    shown = view.trust_view(result(trust={
        "state": "check",
        "reasons": ["Agreement was not measured, so this answer is not confident."],
        "agreement": None}))
    assert "not measured" in shown["sentence"]
    assert shown["reasons"] == ["Agreement was not measured, so this answer is not confident."]


def test_result_without_a_trust_block_is_never_confident():
    old = {k: v for k, v in result().items() if k != "trust"}
    assert view.trust_view(old)["state"] == "check"
    assert view.trust_view({**old, "ok": False})["state"] == "none"


def test_unknown_state_falls_back_to_check():
    assert view.trust_view(result(trust={"state": "sure", "reasons": []}))["state"] == "check"


def test_clarification_text():
    assert view.clarification_text(result(clarification="Which period?")) == "Which period?"
    assert view.clarification_text(result()) is None


def test_details_show_examples_used_and_extra_check_time():
    lines = view.detail_lines(result(examples_used=2, sample_seconds=4.25))
    assert "Examples used: 2" in lines
    assert any(line.startswith("Extra checks took") for line in lines)
    assert not any("Extra checks" in x for x in view.detail_lines(result()))
