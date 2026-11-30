"""Trust state: the rule in core/trust.py, one case per branch."""

from __future__ import annotations

import dataclasses

import pytest

from t2sql.core.trust import HARD_FLAGS, TrustVerdict, decide_state
from t2sql.validation.sanity import Flag


def flag(code: str) -> Flag:
    return Flag(code, f"{code} message")


def test_not_answered_is_none_whatever_the_agreement():
    assert decide_state(1.0, [], answered=False).state == "none"
    assert decide_state(None, [], answered=False).state == "none"


def test_unanimous_and_clean_is_confident():
    verdict = decide_state(1.0, [], answered=True)
    assert verdict.state == "confident"
    assert verdict.reasons


@pytest.mark.parametrize("code", sorted(HARD_FLAGS))
def test_any_hard_flag_blocks_confident(code):
    verdict = decide_state(1.0, [flag(code)], answered=True)
    assert verdict.state == "check"
    assert any("Hard warning" in r for r in verdict.reasons)


@pytest.mark.parametrize("code", ["empty_result", "all_null", "negative_amount", "huge_scale"])
def test_soft_flag_also_gives_check(code):
    verdict = decide_state(1.0, [flag(code)], answered=True)
    assert verdict.state == "check"
    assert not any("Hard warning" in r for r in verdict.reasons)


def test_disagreement_gives_check_with_reason():
    verdict = decide_state(0.67, [], answered=True)
    assert verdict.state == "check"
    assert any("67%" in r for r in verdict.reasons)


def test_unmeasured_agreement_is_at_most_check():
    verdict = decide_state(None, [], answered=True)
    assert verdict.state == "check"
    assert any("not measured" in r for r in verdict.reasons)


def test_unmeasured_agreement_never_confident_even_with_no_flags():
    assert decide_state(None, [], answered=True).state != "confident"


def test_unknown_code_uses_flag_message():
    verdict = decide_state(0.5, [flag("some_new_check")], answered=True)
    assert "some_new_check message" in verdict.reasons


def test_hard_reasons_come_first():
    verdict = decide_state(1.0, [flag("empty_result"), flag("mrr_active_only")], answered=True)
    assert verdict.reasons[0].startswith("Hard warning")


def test_verdict_is_frozen():
    verdict = decide_state(1.0, [], answered=True)
    assert isinstance(verdict, TrustVerdict)
    with pytest.raises(dataclasses.FrozenInstanceError):
        verdict.state = "none"  # type: ignore[misc]
