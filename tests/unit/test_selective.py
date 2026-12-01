"""Unit tests for t2sql.core.selective: hand-computed small cases, no database, no model."""

import pytest

from t2sql.core.consistency import wilson_interval
from t2sql.core.selective import auroc, best_threshold, risk_coverage

# Hand-computed case: N = 4.
#   score 0.9 (correct), 0.9 (wrong), 0.5 (correct), 0.2 (wrong)
SCORES = [0.9, 0.9, 0.5, 0.2]
CORRECT = [True, False, True, False]


def test_risk_coverage_one_row_per_distinct_threshold():
    rows = risk_coverage(SCORES, CORRECT)
    assert [r["threshold"] for r in rows] == [0.9, 0.5, 0.2]


def test_risk_coverage_hand_values():
    top, mid, bottom = risk_coverage(SCORES, CORRECT)

    # threshold 0.9: 2 confident, 1 right. Coverage 2/4, accuracy 1/2, wrong-and-confident 1/4.
    assert top["n_confident"] == 2
    assert top["coverage"] == pytest.approx(0.5)
    assert top["selective_accuracy"] == pytest.approx(0.5)
    assert top["confident_wrong_rate"] == pytest.approx(0.25)
    assert top["wilson_low"] == pytest.approx(wilson_interval(1, 2)[0])
    assert top["wilson_low"] == pytest.approx(0.0945, abs=5e-4)

    # threshold 0.5: 3 confident, 2 right. Coverage 3/4, accuracy 2/3, wrong-and-confident 1/4.
    assert mid["n_confident"] == 3
    assert mid["coverage"] == pytest.approx(0.75)
    assert mid["selective_accuracy"] == pytest.approx(2 / 3)
    assert mid["confident_wrong_rate"] == pytest.approx(0.25)

    # threshold 0.2: everything confident. Coverage 1, accuracy 1/2, wrong-and-confident 2/4.
    assert bottom["coverage"] == pytest.approx(1.0)
    assert bottom["selective_accuracy"] == pytest.approx(0.5)
    assert bottom["confident_wrong_rate"] == pytest.approx(0.5)


def test_risk_coverage_keeps_ties_together():
    rows = risk_coverage([0.7, 0.7, 0.7], [True, False, True])
    assert len(rows) == 1
    assert rows[0]["n_confident"] == 3


def test_risk_coverage_rejects_bad_input():
    with pytest.raises(ValueError):
        risk_coverage([0.5], [True, False])
    with pytest.raises(ValueError):
        risk_coverage([], [])


def test_auroc_hand_value():
    # positives 0.9, 0.5; negatives 0.9, 0.2.
    # pairs: (0.9,0.9)=0.5, (0.9,0.2)=1, (0.5,0.9)=0, (0.5,0.2)=1 -> 2.5 / 4
    assert auroc(SCORES, CORRECT) == pytest.approx(0.625)


def test_auroc_perfect_and_inverted():
    assert auroc([0.9, 0.8, 0.1], [True, True, False]) == pytest.approx(1.0)
    assert auroc([0.9, 0.8, 0.1], [False, False, True]) == pytest.approx(0.0)


def test_auroc_all_ties_is_half():
    assert auroc([0.4, 0.4], [True, False]) == pytest.approx(0.5)


def test_auroc_needs_both_classes():
    with pytest.raises(ValueError):
        auroc([0.1, 0.2], [True, True])


def test_best_threshold_picks_most_coverage_within_budget():
    rows = risk_coverage(SCORES, CORRECT)
    # wrong-and-confident <= 25% and coverage >= 60%: only the 0.5 row (cov 0.75, cw 0.25) fits.
    best = best_threshold(rows, max_confident_wrong=0.25, min_coverage=0.6)
    assert best is not None
    assert best["threshold"] == 0.5


def test_best_threshold_none_when_nothing_fits():
    rows = risk_coverage(SCORES, CORRECT)
    assert best_threshold(rows, max_confident_wrong=0.1, min_coverage=0.6) is None


def test_best_threshold_respects_min_coverage():
    rows = risk_coverage(SCORES, CORRECT)
    # coverage >= 0.8 forces the full set, whose wrong-and-confident rate is 0.5.
    best = best_threshold(rows, max_confident_wrong=0.5, min_coverage=0.8)
    assert best is not None
    assert best["threshold"] == 0.2
