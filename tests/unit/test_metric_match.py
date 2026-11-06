"""Metric shortcut: precision-first matching of a question to one dictionary metric."""

from __future__ import annotations

from datetime import UTC, datetime

from t2sql.core.config import REPO_ROOT
from t2sql.core.metric_render import render_metric_sql
from t2sql.retrieval import metric_match as mm
from t2sql.retrieval.dictionary import load_dictionary

DICT = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")
TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)  # same as Settings.ref_now default


def test_matches_plain_mrr_question() -> None:
    match = mm.match_metric("What is our MRR?", DICT, today=TODAY)
    assert match is not None
    assert match.metric_id == "mrr"
    assert match.overrides is None
    assert match.sql == render_metric_sql(DICT.metrics["mrr"], TODAY)


def test_rejects_breakdown_question() -> None:
    assert mm.match_metric("MRR by plan", DICT, today=TODAY) is None
    assert mm.match_metric("Show MRR per month", DICT, today=TODAY) is None


def test_rejects_ambiguous_revenue_question() -> None:
    # "revenue" fits revenue_total and revenue_this_month about equally: no single answer.
    assert mm.match_metric("What is the revenue?", DICT, today=TODAY) is None


def test_rejects_question_without_any_metric() -> None:
    assert mm.match_metric("hello there", DICT, today=TODAY) is None
    assert mm.match_metric("   ", DICT, today=TODAY) is None


def test_extracts_stated_window_only() -> None:
    match = mm.match_metric("How many churned customers in the last 14 days?", DICT, today=TODAY)
    assert match is not None
    assert match.metric_id == "churned_customers"
    assert match.overrides == {"window_days": 14}
    assert "make_interval(days => 14)" in match.sql


def test_rejects_unsupported_time_phrase() -> None:
    # revenue_total has no time window, so "last 30 days" must not be silently ignored.
    assert mm.match_metric("How much revenue in the last 30 days?", DICT, today=TODAY) is None


def test_today_is_required_and_drives_the_rendered_sql() -> None:
    import pytest

    with pytest.raises(TypeError):
        mm.match_metric("What is our MRR?", DICT)  # type: ignore[call-arg]
    later = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)
    match = mm.match_metric("What is our MRR?", DICT, today=later)
    assert match is not None
    assert match.sql == render_metric_sql(DICT.metrics["mrr"], later)
