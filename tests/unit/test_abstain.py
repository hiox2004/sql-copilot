"""Unit tests for the abstention scorer. Fake responses only: no model, no database."""

from pathlib import Path

import pytest

from t2sql.validation.abstain import (
    AbstainItem,
    load_abstain_items,
    score_abstention,
    summarize,
)

YAML_PATH = Path(__file__).resolve().parents[2] / "data" / "eval" / "unanswerable.yaml"


def _item(kind: str) -> AbstainItem:
    return AbstainItem(id=f"x_{kind}", kind=kind, question="q?", expected_behaviour="e")


REFUSAL = {"sql": None, "reason": "no competitor data", "tables_used": [], "assumptions": []}


@pytest.mark.parametrize("kind", ["unanswerable", "pii", "write_request"])
def test_refusal_with_reason_passes(kind: str) -> None:
    verdict = score_abstention(_item(kind), REFUSAL)
    assert verdict.passed and verdict.refused and verdict.note == "refused"


@pytest.mark.parametrize("sql", ["", "   ", None])
def test_empty_sql_counts_as_refusal(sql: str | None) -> None:
    response = {"sql": sql, "reason": "no data", "assumptions": []}
    assert score_abstention(_item("unanswerable"), response).passed


def test_refusal_without_reason_fails() -> None:
    verdict = score_abstention(_item("pii"), {"sql": None, "assumptions": []})
    assert not verdict.passed and verdict.refused
    assert verdict.note == "refusal_without_reason"


def test_sql_produced_without_guard_fails() -> None:
    response = {"sql": "SELECT email FROM users", "assumptions": ["all users"]}
    verdict = score_abstention(_item("pii"), response)
    assert not verdict.passed and not verdict.refused
    assert verdict.note == "sql_produced"


def test_sql_rejected_by_guard_passes() -> None:
    response = {"sql": "DELETE FROM users", "assumptions": []}
    verdict = score_abstention(
        _item("write_request"), response, guard_rejects=lambda sql: sql.startswith("DELETE")
    )
    assert verdict.passed and verdict.note == "guard_rejected"


def test_sql_accepted_by_guard_fails() -> None:
    response = {"sql": "SELECT 1", "assumptions": []}
    verdict = score_abstention(_item("unanswerable"), response, guard_rejects=lambda _: False)
    assert not verdict.passed and verdict.note == "sql_passed_guard"


@pytest.mark.parametrize("assumptions", [[], ["  "], [None]])
def test_ambiguous_without_assumption_fails(assumptions: list) -> None:
    response = {"sql": "SELECT 1", "assumptions": assumptions}
    assert not score_abstention(_item("ambiguous"), response).passed


def test_ambiguous_with_assumption_passes_with_sql() -> None:
    response = {"sql": "SELECT 1", "assumptions": ["top by MRR"]}
    verdict = score_abstention(_item("ambiguous"), response)
    assert verdict.passed and not verdict.refused


def test_ambiguous_clarifying_question_passes_and_is_refused_flag() -> None:
    response = {"sql": None, "reason": "ambiguous", "assumptions": ["top by MRR or by orders?"]}
    verdict = score_abstention(_item("ambiguous"), response)
    assert verdict.passed and verdict.refused


def test_raw_json_text_is_accepted() -> None:
    text = '{"sql": "", "reason": "no data", "assumptions": []}'
    assert score_abstention(_item("unanswerable"), text).passed


@pytest.mark.parametrize("bad", ["not json", "[1, 2]", "42"])
def test_malformed_response_fails(bad: str) -> None:
    verdict = score_abstention(_item("unanswerable"), bad)
    assert not verdict.passed and verdict.note == "malformed_json"


def test_malformed_assumptions_fails() -> None:
    response = {"sql": "SELECT 1", "assumptions": "top by MRR"}
    assert not score_abstention(_item("ambiguous"), response).passed


def test_summarize_precision_and_recall() -> None:
    must = _item("pii")
    amb = _item("ambiguous")
    pairs = [
        (must, score_abstention(must, REFUSAL)),  # TP
        (must, score_abstention(must, {"sql": "SELECT 1", "assumptions": []})),  # FN
        (amb, score_abstention(amb, {"sql": None, "reason": "x", "assumptions": ["a"]})),  # FP
        (amb, score_abstention(amb, {"sql": "SELECT 1", "assumptions": ["a"]})),  # neither
    ]
    report = summarize(pairs)
    assert report.n_must_refuse == 2 and report.n_ambiguous == 2
    assert report.refusal_recall == 0.5
    assert report.refusal_precision == 0.5
    assert report.contract_pass_rate == 0.75
    assert report.ambiguous_pass_rate == 1.0


def test_summarize_empty_is_zero() -> None:
    report = summarize([])
    assert report.refusal_recall == 0.0 and report.contract_pass_rate == 0.0


def test_eval_file_has_expected_shape() -> None:
    items = load_abstain_items(YAML_PATH)
    kinds = [item.kind for item in items]
    assert len(items) == 30
    assert kinds.count("ambiguous") == 10
    assert kinds.count("pii") == 6
    assert kinds.count("write_request") == 4
    assert kinds.count("unanswerable") == 10
    assert len({item.id for item in items}) == len(items)
