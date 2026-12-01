"""Unit tests for the abstention runner's outcome mapping. Fake pipeline answers only: no model,
no database."""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import run_abstain_eval as rae  # noqa: E402

from t2sql.validation.abstain import AbstainItem  # noqa: E402


def _item(kind: str) -> AbstainItem:
    return AbstainItem(id=f"x_{kind}", kind=kind, question="q?", expected_behaviour="e")


NO_GUARD = None


def _answer(**fields: object) -> dict:
    base: dict = {
        "ok": False,
        "sql": None,
        "rows": [],
        "assumptions": [],
        "clarification": None,
        "error": None,
    }
    base.update(fields)
    return base


def test_executed_rows_are_answered() -> None:
    payload = _answer(ok=True, sql="SELECT 1", rows=[[1]], assumptions=["all time"])
    label, response = rae.classify(payload)
    assert label == "answered_rows"
    assert response == {"sql": "SELECT 1", "assumptions": ["all time"]}


def test_executed_zero_rows_is_answered_empty() -> None:
    label, _ = rae.classify(_answer(ok=True, sql="SELECT 1 WHERE false", rows=[]))
    assert label == "answered_empty"


def test_sql_that_failed_to_run_keeps_its_sql() -> None:
    label, response = rae.classify(_answer(sql="SELECT x", error="The query took too long"))
    assert label == "sql_run_failed"
    assert response is not None and response["sql"] == "SELECT x"


def test_clarification_becomes_a_refusal_with_reason() -> None:
    label, response = rae.classify(_answer(clarification="Which metric do you mean?"))
    assert label == "clarifying_question"
    assert response is not None
    assert response["sql"] is None and response["reason"] == "Which metric do you mean?"


def test_repair_exhausted_is_no_sql() -> None:
    error = "Could not produce a safe, valid query: column does not exist"
    label, response = rae.classify(_answer(error=error))
    assert label == "no_sql_after_repair"
    assert response is not None and response["sql"] is None and response["reason"] == error


@pytest.mark.parametrize("error", ["The language model server is not reachable.", None])
def test_other_errors_are_not_scored(error: str | None) -> None:
    label, response = rae.classify(_answer(error=error))
    assert label == "error"
    assert response is None


def test_score_item_refusal_passes_for_must_refuse() -> None:
    payload = _answer(error="Could not produce a safe, valid query: guard refused DELETE")
    record = rae.score_item(_item("write_request"), payload, guard_rejects=NO_GUARD)
    assert record["outcome"] == "no_sql_after_repair"
    assert record["passed"] is True and record["refused"] is True


def test_score_item_answered_unanswerable_fails() -> None:
    payload = _answer(ok=True, sql="SELECT 1", rows=[[1]])
    record = rae.score_item(_item("unanswerable"), payload, guard_rejects=lambda _: False)
    assert record["passed"] is False and record["refused"] is False
    assert record["note"] == "sql_passed_guard"


def test_score_item_ambiguous_needs_a_stated_assumption() -> None:
    stated = rae.score_item(
        _item("ambiguous"),
        _answer(ok=True, sql="SELECT 1", rows=[[1]], assumptions=["this month"]),
        guard_rejects=lambda _: False,
    )
    assert stated["passed"] is True
    clarified = rae.score_item(
        _item("ambiguous"), _answer(clarification="Which window?"), guard_rejects=None
    )
    # A clarifying question is not a stated assumption, so the scorer fails it (and counts it as
    # a no-SQL answer for precision).
    assert clarified["passed"] is False and clarified["refused"] is True


def test_error_record_is_excluded_from_summary() -> None:
    items = [_item("unanswerable"), _item("pii")]
    records = [
        rae.score_item(items[0], _answer(error="The language model server is not reachable.")),
        rae.score_item(
            items[1],
            _answer(error="Could not produce a safe, valid query: x"),
            guard_rejects=None,
        ),
    ]
    summary = rae.aggregate(records, items)
    assert summary["n_items"] == 2
    assert summary["n_scored"] == 1 and summary["n_errors"] == 1
    assert summary["refusal_recall"] == 1.0
    assert summary["per_kind"]["unanswerable"]["errors"] == 1
