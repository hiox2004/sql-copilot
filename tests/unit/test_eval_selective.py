"""Unit tests for scripts/audit/eval_selective.py on tiny hand-made items (no DB, no model)."""

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "eval_selective", REPO / "scripts" / "audit" / "eval_selective.py"
)
es = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(es)


def _item(hits, n, greedy_correct, matches, sql="SELECT 1", status="ok"):
    samples = [
        {
            "status": "ok" if m else "exec",
            "sql": sql,
            "rows": [[1]],
            "row_count": 1,
            "matches_greedy": m,
        }
        for m in matches
    ]
    return {
        "greedy_correct": greedy_correct,
        "greedy_status": status,
        "greedy_sql": sql,
        "greedy_rows": [[1]],
        "greedy_row_count": 1,
        "agreement_hits": hits,
        "n_answers": n,
        "samples": samples,
    }


def test_sample_matches_reads_stored_flags():
    it = _item(2, 3, True, [True, False, True])
    assert es.sample_matches(it) == [True, False, True]


def test_two_sample_signal_uses_sample_one_only():
    items = [
        _item(4, 4, True, [True, True, True]),  # a2 = (1+1)/3
        _item(2, 4, False, [False, True, True]),  # a2 = (1+0)/3 although a3 = 0.5
    ]
    correct, signals = es.build_signals(items)
    assert correct == [True, False]
    assert signals["a2 (row agreement, 2 samples)"] == pytest.approx([2 / 3, 1 / 3])
    assert signals["a3 (row agreement, 3 samples)"] == pytest.approx([1.0, 0.5])


def test_failed_greedy_scores_zero_for_both_agreement_signals():
    it = _item(0, 4, False, [False, False, False], sql=None, status="no_json")
    _, signals = es.build_signals([it])
    assert signals["a2 (row agreement, 2 samples)"] == [0.0]
    assert signals["a3 (row agreement, 3 samples)"] == [0.0]


def test_tie_break_only_orders_within_a_level():
    short = _item(4, 4, True, [True, True, True], sql="SELECT 1")
    long = _item(4, 4, True, [True, True, True], sql="SELECT " + "x, " * 300 + "1")
    _, signals = es.build_signals([short, long])
    a3_tie = signals["a3_tie (a3 + length tie-break)"]
    assert a3_tie[0] > a3_tie[1]
    assert a3_tie[1] < 1.0 + 0.01 and a3_tie[0] < 1.0 + 0.01
    # a lower agreement level never overtakes a higher one, whatever the lengths
    lower = _item(3, 4, True, [True, True, False], sql="SELECT 1")
    _, s2 = es.build_signals([long, lower])
    assert s2["a3_tie (a3 + length tie-break)"][0] > s2["a3_tie (a3 + length tie-break)"][1]


def test_recheck_flags_a_wrong_stored_match():
    good = _item(2, 3, True, [True, False, True])
    assert es.recheck_matches([good]) == (1, 0)
    bad = _item(2, 3, True, [True, True, True])  # stored says match, rows say [[1]] vs [[1]]
    bad["samples"][1]["rows"] = [[2]]
    bad["samples"][1]["matches_greedy"] = True
    assert es.recheck_matches([bad]) == (1, 1)


def test_recheck_skips_items_with_truncated_rows():
    it = _item(1, 2, True, [True])
    it["greedy_row_count"] = 80  # more than the stored 50: cannot be rechecked exactly
    assert es.recheck_matches([it]) == (0, 0)


def test_paired_gap_is_zero_for_identical_signals():
    correct = [True, True, False, False, True, False]
    score = [0.9, 0.8, 0.2, 0.1, 0.7, 0.3]
    point, lo, hi = es.paired_auroc_gap(score, score, correct)
    assert point == pytest.approx(0.0)
    assert lo == pytest.approx(0.0) and hi == pytest.approx(0.0)
