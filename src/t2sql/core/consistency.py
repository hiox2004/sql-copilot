"""Self-consistency: do a model's sampled answers agree with its greedy answer?

Pure logic, no database and no model. The runner (scripts/run_consistency_eval.py) executes each
answer and passes the rows here. An answer is an `Answer` whose `rows` is None when the SQL failed
the Guard, failed to execute, or was not valid JSON. Failed answers never match anything.

Agreement of an item = (answers whose rows match the greedy answer's rows) / (N+1),
where the N+1 answers include the greedy one.
The greedy answer counts as matching itself when it executes. If the greedy answer failed, nothing
can match it, so agreement is 0.

Analysis (`analyze_items`) is offline: it reads the per-item records written by the runner and
reports how well agreement predicts a correct greedy answer.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from t2sql.core.result_compare import Row, results_match

Z_95 = 1.959963984540054  # two-sided 95% normal quantile
COVERAGE_THRESHOLDS: tuple[tuple[str, float], ...] = (
    ("agreement == 1.0", 1.0),
    ("agreement >= 0.67", 0.67),
    ("agreement >= 0.5", 0.5),
)
_EPS = 1e-9


@dataclass(frozen=True)
class Answer:
    """The rows one SQL answer returned, or None when it failed guard, execution or parsing."""

    rows: tuple[Row, ...] | None

    @property
    def ok(self) -> bool:
        return self.rows is not None


def same_rows(
    expected: Sequence[Sequence[Any]] | None,
    actual: Sequence[Sequence[Any]] | None,
    *,
    order_matters: bool = False,
) -> bool:
    """Scoring rule of the eval (result rows, not SQL text). A missing side never matches."""
    if expected is None or actual is None:
        return False
    return results_match(expected, actual, order_matters=order_matters)


def agreement_counts(
    greedy: Answer, samples: Sequence[Answer], *, order_matters: bool = False
) -> tuple[int, int]:
    """(hits, total) over greedy plus samples. Total is len(samples) + 1."""
    answers = [greedy, *samples]
    total = len(answers)
    if greedy.rows is None:
        return 0, total
    hits = sum(1 for a in answers if same_rows(greedy.rows, a.rows, order_matters=order_matters))
    return hits, total


def agreement(greedy: Answer, samples: Sequence[Answer], *, order_matters: bool = False) -> float:
    hits, total = agreement_counts(greedy, samples, order_matters=order_matters)
    return hits / total


def cluster_by_rows(answers: Sequence[Answer], *, order_matters: bool = False) -> list[list[int]]:
    """Group the executed answers by result rows. Each cluster lists indices, lowest first.

    Failed answers are left out of every cluster. Clusters come out in order of first index.
    Each answer joins the first cluster whose representative it matches.
    """
    clusters: list[list[int]] = []
    for idx, answer in enumerate(answers):
        if not answer.ok:
            continue
        for cluster in clusters:
            rep = answers[cluster[0]]
            if same_rows(rep.rows, answer.rows, order_matters=order_matters):
                cluster.append(idx)
                break
        else:
            clusters.append([idx])
    return clusters


def majority_answer(answers: Sequence[Answer], *, order_matters: bool = False) -> int | None:
    """Index of the answer in the largest result cluster, or None when nothing executed.

    Ties go to the cluster with the lowest index, so the greedy answer (index 0) wins a tie.
    """
    clusters = cluster_by_rows(answers, order_matters=order_matters)
    if not clusters:
        return None
    best = max(clusters, key=lambda c: (len(c), -c[0]))
    return best[0]


# ---------------------------------------------------------------- offline analysis


def auc(scores: Sequence[float], labels: Sequence[bool]) -> float:
    """ROC AUC by the rank method (Mann-Whitney U); ties count half. Needs both classes."""
    pos = [s for s, y in zip(scores, labels, strict=True) if y]
    neg = [s for s, y in zip(scores, labels, strict=True) if not y]
    if not pos or not neg:
        raise ValueError("AUC needs at least one positive and one negative item")
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def hanley_mcneil_se(area: float, n_pos: int, n_neg: int) -> float:
    """Standard error of an AUC (Hanley and McNeil, 1982)."""
    q1 = area / (2 - area)
    q2 = 2 * area * area / (1 + area)
    var = (
        area * (1 - area) + (n_pos - 1) * (q1 - area * area) + (n_neg - 1) * (q2 - area * area)
    ) / (n_pos * n_neg)
    return math.sqrt(max(var, 0.0))


def wilson_interval(successes: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson score interval for a proportion. n=0 gives the whole [0, 1] range."""
    if n <= 0:
        return 0.0, 1.0
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def accuracy_at_coverage(
    items: Sequence[tuple[int, int, bool]], threshold: float
) -> dict[str, Any]:
    """Keep items as (agreement_hits, n_answers, greedy_correct) with agreement >= threshold.

    Returns coverage (share of items kept), accuracy of the kept greedy answers, and its Wilson
    interval. Accuracy is None when nothing is kept.
    """
    total = len(items)
    kept = [correct for hits, n, correct in items if hits / n >= threshold - _EPS]
    n_kept = len(kept)
    correct = sum(kept)
    lo, hi = wilson_interval(correct, n_kept)
    return {
        "threshold": threshold,
        "n_kept": n_kept,
        "n_total": total,
        "coverage": round(n_kept / total, 4) if total else 0.0,
        "accuracy": round(correct / n_kept, 4) if n_kept else None,
        "accuracy_ci95": [round(lo, 4), round(hi, 4)] if n_kept else None,
    }


def mcnemar_exact_p(b: int, c: int) -> float:
    """Two-sided exact McNemar p for discordant counts b and c."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


def analyze_items(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Offline report over per-item records.

    Each record needs: agreement_hits, n_answers, greedy_correct (bool), majority_correct (bool).
    """
    if not items:
        raise ValueError("no items to analyse")
    keyed = [
        (int(r["agreement_hits"]), int(r["n_answers"]), bool(r["greedy_correct"])) for r in items
    ]
    scores = [hits / n for hits, n, _ in keyed]
    labels = [correct for _, _, correct in keyed]
    n_pos, n_neg = sum(labels), len(labels) - sum(labels)
    report: dict[str, Any] = {
        "n": len(items),
        "greedy_correct": n_pos,
        "greedy_accuracy": round(n_pos / len(items), 4),
        "greedy_accuracy_ci95": [round(x, 4) for x in wilson_interval(n_pos, len(items))],
    }
    if n_pos and n_neg:
        area = auc(scores, labels)
        se = hanley_mcneil_se(area, n_pos, n_neg)
        report["auc"] = {
            "auc": round(area, 4),
            "se_hanley_mcneil": round(se, 4),
            "ci95": [round(max(0.0, area - Z_95 * se), 4), round(min(1.0, area + Z_95 * se), 4)],
        }
    else:
        report["auc"] = None  # one class only: AUC is undefined
    report["coverage"] = [
        {"rule": name, **accuracy_at_coverage(keyed, thr)} for name, thr in COVERAGE_THRESHOLDS
    ]
    if all("majority_correct" in r for r in items):
        maj = [bool(r["majority_correct"]) for r in items]
        b = sum(1 for g, m in zip(labels, maj, strict=True) if g and not m)  # greedy only
        c = sum(1 for g, m in zip(labels, maj, strict=True) if m and not g)  # majority only
        report["majority_vote"] = {
            "majority_correct": sum(maj),
            "majority_accuracy": round(sum(maj) / len(items), 4),
            "majority_accuracy_ci95": [round(x, 4) for x in wilson_interval(sum(maj), len(items))],
            "greedy_only_correct": b,
            "majority_only_correct": c,
            "mcnemar_exact_p": round(mcnemar_exact_p(b, c), 4),
        }
    return report
