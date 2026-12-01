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

import sqlglot
from sqlglot import exp

from t2sql.core.consistency import auc, wilson_interval
from t2sql.core.profile import load_profile
from t2sql.core.result_compare import results_match
from t2sql.core.selective import auroc, best_threshold, risk_coverage
from t2sql.dialects import get_dialect
from t2sql.retrieval.ambiguity import detect_ambiguity
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.definition_check import check_definitions
from t2sql.validation.golden import load_all_golden
from t2sql.validation.splits import split_of
from t2sql.validation.units_check import check_units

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


# ---- Candidate trust rules (entry 050, step 1): fixed list, chosen once on dev ----------------
RULE_R1 = "R1 a3 = 1.0 (all three samples agree with greedy)"
RULE_R2 = "R2 R1 + no answer flags (units, definition, ambiguity)"
RULE_R3 = "R3 R1 + SQL-length cut (entry 039 tie-break, cut chosen on dev)"
MAX_CONFIDENT_WRONG_SELECT = 0.05  # the selection bar (Phase 2 target)
MIN_COVERAGE_FALLBACK = 0.50  # only used when no rule meets the bar
FLAG_AMBIGUOUS = "ambiguous"


def rule_metrics(confident: Sequence[bool], correct: Sequence[bool]) -> dict[str, Any]:
    """Coverage, confident-but-wrong / all, selective accuracy and Wilson low for a 0/1 rule."""
    n = len(correct)
    k = sum(1 for c in confident if c)
    ok = sum(1 for c, y in zip(confident, correct, strict=True) if c and y)
    wrong = k - ok
    lo, _ = wilson_interval(ok, k)
    return {
        "coverage": k / n,
        "n_confident": k,
        "selective_accuracy": (ok / k) if k else None,
        "wilson_low": lo if k else None,
        "confident_wrong_rate": wrong / n,
    }


def length_cut_rule(a3: Sequence[float], lengths: Sequence[int], correct: Sequence[bool]) -> dict:
    """R3: a3 = 1.0 and SQL length (characters) at or below a cut. The cut is the integer among the
    all-agree items' lengths that gives the most coverage while confident-but-wrong stays at or
    under the bar (ties on coverage go to the higher selective accuracy, as best_threshold does).
    Same dev result as the entry 039 tie-break; the integer form is what production would use."""
    all_agree = [i for i, s in enumerate(a3) if s == 1.0]
    best: tuple[float, float, int] | None = None  # (coverage, selective accuracy, cut)
    best_metrics: dict[str, Any] | None = None
    for cut in sorted({lengths[i] for i in all_agree}):
        confident = [s == 1.0 and n <= cut for s, n in zip(a3, lengths, strict=True)]
        m = rule_metrics(confident, correct)
        if m["confident_wrong_rate"] > MAX_CONFIDENT_WRONG_SELECT + 1e-9:
            continue
        key = (m["coverage"], m["selective_accuracy"] or 0.0, cut)
        if best is None or key[:2] > best[:2]:
            best, best_metrics = key, m
    if best is None or best_metrics is None:
        return {"cut": None, "metrics": rule_metrics([False] * len(correct), correct)}
    return {"cut": best[2], "metrics": best_metrics}


def candidate_rules(
    items: Sequence[dict[str, Any]], flagged: Sequence[bool]
) -> dict[str, dict[str, Any]]:
    """Metrics of R1, R2, R3 on the same items. `flagged[i]` = greedy answer i raised a flag."""
    correct = [bool(it["greedy_correct"]) for it in items]
    a3 = [it["agreement_hits"] / it["n_answers"] for it in items]
    r1 = [s == 1.0 for s in a3]
    r2 = [c and not f for c, f in zip(r1, flagged, strict=True)]
    lengths = [_sql_len(it["greedy_sql"]) for it in items]
    r3 = length_cut_rule(a3, lengths, correct)
    return {
        RULE_R1: rule_metrics(r1, correct),
        RULE_R2: rule_metrics(r2, correct),
        RULE_R3: {**r3["metrics"], "cut": r3["cut"]},
    }


def choose_rule(cands: dict[str, dict[str, Any]]) -> tuple[str, bool]:
    """(rule name, met_bar). Highest coverage among rules at or under the bar; if none, the lowest
    confident-but-wrong among rules with coverage >= 50%."""
    under = [
        (name, m)
        for name, m in cands.items()
        if m["confident_wrong_rate"] <= MAX_CONFIDENT_WRONG_SELECT + 1e-9
    ]
    if under:
        name = max(under, key=lambda p: p[1]["coverage"])[0]
        return name, True
    half = [(name, m) for name, m in cands.items() if m["coverage"] >= MIN_COVERAGE_FALLBACK]
    if not half:
        raise ValueError("no candidate rule reaches 50% coverage")
    return min(half, key=lambda p: p[1]["confident_wrong_rate"])[0], False


def _output_columns(sql: str, sqlglot_name: str | None) -> list[str]:
    try:
        tree = sqlglot.parse_one(sql, read=sqlglot_name)
    except sqlglot.errors.SqlglotError:
        return []
    if not isinstance(tree, exp.Select):
        return []
    return [e.alias_or_name for e in tree.expressions]


def flag_codes(question: str, sql: str, dictionary: Any, sqlglot_name: str | None) -> list[str]:
    """Answer flags the way the trust layer sees them offline: units, definition, ambiguity.
    The row-based sanity checks need result rows and are not part of R2 (see entry 050)."""
    units = check_units(sql, _output_columns(sql, sqlglot_name), [], question,
                        sqlglot_dialect=sqlglot_name)
    defs = check_definitions(question, sql, sqlglot_dialect=sqlglot_name)
    codes = [f.code for f in units] + [f.code for f in defs]
    if detect_ambiguity(question, dictionary):
        codes.append(FLAG_AMBIGUOUS)
    return codes


def offline_flags(items: Sequence[dict[str, Any]]) -> list[bool]:
    """Per item: does the greedy SQL raise a flag? Computed from the stored SQL and the question.

    Questions are read for DEV ids only (the split is checked before a question is kept); the
    golden loader parses every golden file, but nothing outside the run file's dev ids is kept.
    """
    repo = REPO
    profile = load_profile(repo / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(repo / profile.dictionary)
    sqlglot_name = get_dialect(profile.dialect).sqlglot_name
    wanted = {it["id"] for it in items}
    questions: dict[str, str] = {}
    for g in load_all_golden(repo / "data" / "eval" / "golden"):
        if g.id in wanted and split_of(g.template) == "dev":
            questions[g.id] = g.question
    missing = [it["id"] for it in items if it["id"] not in questions]
    if missing:
        raise ValueError(f"no dev question for {len(missing)} run items, e.g. {missing[:3]}")
    out = []
    for it in items:
        sql = it["greedy_sql"] or ""
        codes = (
            flag_codes(questions[it["id"]], sql, dictionary, sqlglot_name) if sql.strip() else []
        )
        out.append(bool(codes))
    return out


FROZEN_R3_CUT = 257  # chosen on dev in entry 050 step 1; held-out reports apply it, never re-choose


def frozen_r3_metrics(items: Sequence[dict[str, Any]], cut: int = FROZEN_R3_CUT) -> dict[str, Any]:
    """R3 with a FIXED cut (no choice on this data): a3 = 1.0 and len(greedy SQL) <= cut.
    This is the only way a held-out set is scored (entry 050, Step 1)."""
    correct = [bool(it["greedy_correct"]) for it in items]
    a3 = [it["agreement_hits"] / it["n_answers"] for it in items]
    lengths = [_sql_len(it["greedy_sql"]) for it in items]
    confident = [s == 1.0 and n <= cut for s, n in zip(a3, lengths, strict=True)]
    return {"cut": cut, **rule_metrics(confident, correct)}


def print_frozen_r3(items: Sequence[dict[str, Any]], cut: int = FROZEN_R3_CUT) -> None:
    m = frozen_r3_metrics(items, cut)
    sel = "n/a" if m["selective_accuracy"] is None else _fmt_pct(m["selective_accuracy"])
    wlo = "n/a" if m["wilson_low"] is None else _fmt_pct(m["wilson_low"])
    verdict = "PASS" if m["confident_wrong_rate"] <= MAX_CONFIDENT_WRONG + 1e-9 and (
        m["coverage"] >= MIN_COVERAGE - 1e-9) else "FAIL"
    print(f"Frozen R3 (a3 = 1.0 and len <= {cut}), n={len(items)}:")
    print(f"  coverage {_fmt_pct(m['coverage'])} ({m['n_confident']})  "
          f"conf_wrong/all {_fmt_pct(m['confident_wrong_rate'])}  sel_acc {sel}  "
          f"wilson_lo {wlo}  pre-set target: {verdict}")


def print_rule_table(items: Sequence[dict[str, Any]], flagged: Sequence[bool]) -> str:
    cands = candidate_rules(items, flagged)
    print(f"Candidate rules (dev n={len(items)}; flags raised on {sum(flagged)} answers):")
    print("  rule                                                 cov    n_conf  cw/all  "
          "sel_acc  wilson_lo  R3 cut")
    for name, m in cands.items():
        cut = m.get("cut")
        sel = "n/a" if m["selective_accuracy"] is None else _fmt_pct(m["selective_accuracy"])
        wlo = "n/a" if m["wilson_low"] is None else _fmt_pct(m["wilson_low"])
        cut_s = "" if cut is None else f"len <= {cut}"
        print(
            f"  {name:52s} {_fmt_pct(m['coverage'])} {m['n_confident']:6d}  "
            f"{_fmt_pct(m['confident_wrong_rate'])}  {sel:>7s}  {wlo:>8s}  {cut_s}"
        )
    chosen, met = choose_rule(cands)
    note = "meets the dev bar" if met else "MISSES the dev bar; fallback used"
    print(f"Chosen by the fixed procedure: {chosen} ({note})")
    print()
    return chosen


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", type=Path, default=DEFAULT_RUN)
    parser.add_argument(
        "--frozen-cut",
        type=int,
        default=None,
        help="held-out mode: score the frozen R3 with this fixed cut only (no dev-style choice)",
    )
    args = parser.parse_args(argv)
    data = json.loads(args.run.read_text(encoding="utf-8"))
    if args.frozen_cut is not None:
        print_frozen_r3(data["items"], args.frozen_cut)
        return 0
    print_report(data)
    print_rule_table(data["items"], offline_flags(data["items"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
