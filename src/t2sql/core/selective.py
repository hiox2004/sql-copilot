"""Selective answering: answer confidently only when a confidence score is high enough.

Pure logic, no database and no model. Given a confidence score per question and whether the greedy
answer was correct, this module builds the risk-coverage curve and picks a threshold under a
budget for confident-but-wrong answers.

Definitions (N = all questions, not only the confident ones):
  coverage               = n_confident / N
  selective_accuracy     = correct among the confident / n_confident
  wilson_low             = lower 95% Wilson bound of selective_accuracy
  confident_wrong_rate   = (confident and wrong) / N
A question is confident when its score is >= threshold.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from t2sql.core.consistency import auc, wilson_interval


def _check_pairs(scores: Sequence[float], correct: Sequence[bool]) -> None:
    if len(scores) != len(correct):
        raise ValueError(f"scores ({len(scores)}) and correct ({len(correct)}) differ in length")
    if not scores:
        raise ValueError("no items")


def risk_coverage(scores: Sequence[float], correct: Sequence[bool]) -> list[dict[str, Any]]:
    """One row per distinct score, from the highest threshold down to everything confident.

    Questions with equal scores are kept or dropped together, so each row is a real threshold.
    """
    _check_pairs(scores, correct)
    total = len(scores)
    pairs = sorted(zip(scores, correct, strict=True), key=lambda p: -p[0])
    rows: list[dict[str, Any]] = []
    n_conf = 0
    n_ok = 0
    i = 0
    while i < total:
        threshold = pairs[i][0]
        while i < total and pairs[i][0] == threshold:
            n_conf += 1
            n_ok += 1 if pairs[i][1] else 0
            i += 1
        lo, _ = wilson_interval(n_ok, n_conf)
        rows.append(
            {
                "threshold": threshold,
                "coverage": n_conf / total,
                "n_confident": n_conf,
                "selective_accuracy": n_ok / n_conf,
                "wilson_low": lo,
                "confident_wrong_rate": (n_conf - n_ok) / total,
            }
        )
    return rows


def auroc(scores: Sequence[float], correct: Sequence[bool]) -> float:
    """ROC AUC of the score for predicting a correct answer (Mann-Whitney; ties count half).

    Delegates to t2sql.core.consistency.auc so the two modules cannot disagree.
    Raises ValueError when all answers are correct or all are wrong (AUC is undefined).
    """
    _check_pairs(scores, correct)
    return auc(scores, correct)


def best_threshold(
    rows: Sequence[Mapping[str, Any]], max_confident_wrong: float, min_coverage: float
) -> dict[str, Any] | None:
    """The row with the most coverage that keeps confident_wrong_rate <= max_confident_wrong
    and coverage >= min_coverage. Ties on coverage go to the higher selective accuracy.

    Returns None when no row meets both limits.
    """
    eps = 1e-9
    ok = [
        r
        for r in rows
        if r["confident_wrong_rate"] <= max_confident_wrong + eps
        and r["coverage"] >= min_coverage - eps
    ]
    if not ok:
        return None
    return dict(max(ok, key=lambda r: (r["coverage"], r["selective_accuracy"])))
