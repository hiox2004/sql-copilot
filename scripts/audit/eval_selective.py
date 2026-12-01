"""Offline: how well does row-based self-consistency support selective answering on the DEV split?

Reads eval/results/consistency_v4_rows.json (no database, no model). The runner stores, for every
answer, its status, its SQL, its first 50 result rows, and `matches_greedy` (whether its FULL result
equals the greedy result, computed in the run with results_match). So 2-sample and 3-sample row
agreement can both be read from the same file.

Signals (each a score per item, higher = more confident):
  a3        3-sample row agreement: agreement_hits / n_answers (the runner's own value)
  a2        2-sample row agreement: greedy plus sample 1 only, (1 + matches[0]) / 3
  a3_tie    a3 + a fixed SQL-length tie-break (shorter = more confident), as in
            docs/audit/16-selective-offline.md. The tie-break is at most 0.01, below the smallest
            step of a3 (0.25), so it only orders items inside one agreement level.
  a2_tie    a2 + the same tie-break (reference)
  len_only  negative SQL length (reference, AUROC only)

Checks printed before the signals:
  * stored matches are recomputed from the stored rows wherever both sides have <= 50 rows
    (complete rows, so the recomputation is exact); mismatches are reported, not hidden.
  * failed samples (guard, exec, timeout, no_json, truncated) never match; their count is reported.

Threshold note: the target check (confident-but-wrong <= 5% at coverage >= 60%) and the tie-break
weight were chosen on DEV in entry 016. Any threshold printed here is dev-chosen and optimistic.

Usage (venv active):
    python scripts/audit/eval_selective.py [--run FILE]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from t2sql.core.consistency import auc
from t2sql.core.result_compare import results_match
from t2sql.core.selective import auroc, best_threshold, risk_coverage

REPO = Path(__file__).resolve().parents[2]
DEFAULT_RUN = REPO / "eval" / "results" / "consistency_v4_rows.json"
ROWS_STORED = 50  # must match scripts/run_consistency_eval.py
TARGET_COVERAGES = (0.5, 0.6, 0.7, 0.8, 1.0)
MAX_CONFIDENT_WRONG = 0.05
MIN_COVERAGE = 0.60
LENGTH_CAP = 1000
TIE_BREAK_WEIGHT = 0.01
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261201
MAX_AUROC_GAP_FOR_TWO_SAMPLES = 0.02  # the verdict rule from docs/audit/16-selective-offline.md


def sample_matches(item: dict[str, Any]) -> list[bool]:
    """Per sample: did its full result match the greedy result (stored in the run)."""
    return [bool(s.get("matches_greedy")) for s in item["samples"]]


def recheck_matches(items: Sequence[dict[str, Any]]) -> tuple[int, int]:
    """(items checked, mismatches): stored matches vs a fresh results_match on the stored rows.

    Only items where greedy and every sample returned at most ROWS_STORED rows are checked, since
    then the stored rows are the full result. Rows went through JSON, so both sides are compared
    in the same JSON form.
    """
    checked = 0
    mismatches = 0
    for it in items:
        g_rows = it.get("greedy_rows")
        if it.get("greedy_status") != "ok" or g_rows is None:
            continue
        if (it.get("greedy_row_count") or 0) > ROWS_STORED:
            continue
        if any(
            s.get("rows") is None or (s.get("row_count") or 0) > ROWS_STORED for s in it["samples"]
        ):
            continue
        checked += 1
        for s, stored in zip(it["samples"], sample_matches(it), strict=True):
            fresh = s["status"] == "ok" and results_match(g_rows, s["rows"])
            if fresh != stored:
                mismatches += 1
    return checked, mismatches


def _sql_len(sql: str | None) -> int:
    return len(sql or "")


def build_signals(items: Sequence[dict[str, Any]]) -> tuple[list[bool], dict[str, list[float]]]:
    correct = [bool(it["greedy_correct"]) for it in items]
    greedy_ok = [it.get("greedy_status") == "ok" for it in items]
    lengths = [_sql_len(it["greedy_sql"]) for it in items]

    a3 = [it["agreement_hits"] / it["n_answers"] for it in items]
    a2: list[float] = []
    for it, ok in zip(items, greedy_ok, strict=True):
        matches = sample_matches(it)
        if not ok or not matches:
            a2.append(0.0)
            continue
        # greedy counts as itself (1), sample 1 counts if it matched; denominator 3.
        a2.append((1 + (1 if matches[0] else 0)) / 3)

    def tie(base: list[float]) -> list[float]:
        return [
            b + TIE_BREAK_WEIGHT * (1 - min(n, LENGTH_CAP) / LENGTH_CAP)
            for b, n in zip(base, lengths, strict=True)
        ]

    signals = {
        "a3 (row agreement, 3 samples)": a3,
        "a2 (row agreement, 2 samples)": a2,
        "a3_tie (a3 + length tie-break)": tie(a3),
        "a2_tie (a2 + length tie-break)": tie(a2),
        "len_only (negative SQL length)": [-float(n) for n in lengths],
    }
    return correct, signals


def paired_auroc_gap(
    a: Sequence[float], b: Sequence[float], correct: Sequence[bool]
) -> tuple[float, float, float]:
    """(point estimate of AUROC(a) - AUROC(b), bootstrap 2.5%, 97.5%) over items, seeded."""
    point = auroc(a, correct) - auroc(b, correct)
    rng = random.Random(BOOTSTRAP_SEED)
    n = len(correct)
    gaps: list[float] = []
    while len(gaps) < BOOTSTRAP_RESAMPLES:
        idx = [rng.randrange(n) for _ in range(n)]
        y = [correct[i] for i in idx]
        if all(y) or not any(y):
            continue
        gaps.append(auc([a[i] for i in idx], y) - auc([b[i] for i in idx], y))
    gaps.sort()
    lo = gaps[int(0.025 * len(gaps))]
    hi = gaps[int(0.975 * len(gaps)) - 1]
    return point, lo, hi


def _row_at(rows: Sequence[dict[str, Any]], target: float) -> dict[str, Any] | None:
    """The smallest-coverage row that reaches the target (scores come in coarse steps)."""
    for r in rows:
        if r["coverage"] >= target - 1e-9:
            return r
    return None


def _fmt_pct(x: float) -> str:
    return f"{100 * x:5.1f}%"


def print_report(data: dict[str, Any]) -> None:
    items = data["items"]
    n = len(items)
    correct, signals = build_signals(items)
    stats = data.get("summary", {}).get("sample_stats", {})
    print(f"items: {n}  greedy correct: {sum(correct)} ({sum(correct) / n:.1%})")
    if stats:
        print(
            f"samples: {stats['samples']}  failed: {stats['failed']} "
            f"({(stats['failure_rate'] or 0):.1%})  refused: {stats['refused']}  "
            f"by status: {stats['by_status']}"
        )
        print(
            f"items with a failed sample: {stats['items_with_any_failed_sample']}  "
            f"sampling seconds per question (mean): {stats['sample_seconds_per_question_mean']}"
        )
    checked, mismatches = recheck_matches(items)
    print(f"stored matches re-checked from stored rows: {checked} items, {mismatches} mismatches")
    print()

    print("AUROC (score -> greedy correct):")
    for name, scores in signals.items():
        print(f"  {name:36s} {auroc(scores, correct):.4f}")
    gap, lo, hi = paired_auroc_gap(
        signals["a3 (row agreement, 3 samples)"],
        signals["a2 (row agreement, 2 samples)"],
        correct,
    )
    print(f"  AUROC a3 - a2: {gap:+.4f}  (paired bootstrap 95%: {lo:+.4f} to {hi:+.4f})")
    verdict = "OK" if abs(gap) <= MAX_AUROC_GAP_FOR_TWO_SAMPLES else "NOT OK"
    print(
        f"  2-sample rule (|gap| <= {MAX_AUROC_GAP_FOR_TWO_SAMPLES}): {verdict} "
        f"(point gap {abs(gap):.4f})"
    )
    print()

    for name, scores in signals.items():
        rows = risk_coverage(scores, correct)
        print(f"Risk-coverage: {name}")
        print("  target  actual  n_conf  sel_acc  wilson_lo  conf_wrong")
        for target in TARGET_COVERAGES:
            r = _row_at(rows, target)
            if r is None:
                print(f"  {_fmt_pct(target)}  (not reachable)")
                continue
            print(
                f"  {_fmt_pct(target)}  {_fmt_pct(r['coverage'])}  {r['n_confident']:6d}  "
                f"{_fmt_pct(r['selective_accuracy'])}  {_fmt_pct(r['wilson_low'])}  "
                f"{_fmt_pct(r['confident_wrong_rate'])}"
            )
        best = best_threshold(rows, MAX_CONFIDENT_WRONG, MIN_COVERAGE)
        if best is None:
            verdict_line = "no threshold meets conf_wrong <= 5% at coverage >= 60%"
        else:
            verdict_line = (
                f"threshold {best['threshold']:.4f}: coverage {best['coverage']:.1%}, "
                f"conf_wrong {best['confident_wrong_rate']:.1%}, "
                f"sel_acc {best['selective_accuracy']:.1%}, "
                f"wilson_lo {best['wilson_low']:.1%} (dev-chosen)"
            )
        print(f"  target check (conf_wrong <= 5%, coverage >= 60%): {verdict_line}")
        print()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", type=Path, default=DEFAULT_RUN)
    args = parser.parse_args(argv)
    data = json.loads(args.run.read_text(encoding="utf-8"))
    print_report(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
