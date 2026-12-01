"""Refused items are their own class and never count as correct (paired_stats)."""

from t2sql.core.paired_stats import FAILURE_CLASSES, failure_class, is_correct


def test_refused_class_is_listed_and_not_unknown():
    assert "refused" in FAILURE_CLASSES
    assert failure_class({"stage": "refused", "refused": True, "match": False}) == "refused"


def test_refusal_by_flag_alone_is_refused():
    assert failure_class({"refused": True}) == "refused"


def test_refused_item_is_not_correct():
    record = {"stage": "refused", "refused": True, "match": False}
    assert is_correct(record) is False


def test_correct_and_wrong_items_keep_their_meaning():
    assert is_correct({"match": True}) is True
    assert failure_class({"stage": "wrong_rows", "match": False}) == "wrong_rows"
    assert is_correct({"stage": "wrong_rows", "match": False}) is False


def test_missing_keys_are_still_unknown_not_refused():
    assert failure_class({}) == "unknown"
