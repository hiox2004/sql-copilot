"""Unit tests for self-consistency: pure logic in t2sql.core.consistency and the runner's helpers.

No database, no model server: fake rows and a fake connection only.
"""

import json
import sys
from pathlib import Path

import pytest

from t2sql.core.consistency import (
    Answer,
    accuracy_at_coverage,
    agreement,
    agreement_counts,
    analyze_items,
    auc,
    cluster_by_rows,
    hanley_mcneil_se,
    majority_answer,
    mcnemar_exact_p,
    wilson_interval,
)

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import run_consistency_eval as rc  # noqa: E402

A = Answer(((1, "x"), (2, "y")))  # rows of answer A
B = Answer(((3, "z"),))  # a different result
FAIL = Answer(None)


def test_agreement_all_match_is_one():
    assert agreement(A, [A, A, A]) == 1.0


def test_agreement_none_match_leaves_only_greedy():
    # Greedy always matches itself, so with no sample matching the score is 1 of N+1.
    assert agreement(A, [B, B, B]) == 0.25


def test_agreement_counts_include_greedy_in_total():
    hits, total = agreement_counts(A, [A, B, B])
    assert (hits, total) == (2, 4)  # greedy matches itself and one sample


def test_failed_samples_count_as_disagreeing():
    assert agreement_counts(A, [FAIL, FAIL, A]) == (2, 4)


def test_failed_greedy_gives_zero_agreement_even_if_samples_agree():
    hits, total = agreement_counts(FAIL, [A, A, A])
    assert (hits, total) == (0, 4)


def test_row_order_matters_only_when_asked():
    swapped = Answer(((2, "y"), (1, "x")))
    assert agreement(A, [swapped], order_matters=False) == 1.0
    assert agreement(A, [swapped], order_matters=True) == 0.5


def test_column_order_is_ignored_like_the_eval():
    flipped = Answer((("x", 1), ("y", 2)))
    assert agreement(A, [flipped]) == 1.0


def test_cluster_by_rows_groups_and_drops_failures():
    answers = [A, B, FAIL, A, B, B]
    assert cluster_by_rows(answers) == [[0, 3], [1, 4, 5]]


def test_cluster_by_rows_empty_when_all_fail():
    assert cluster_by_rows([FAIL, FAIL]) == []


def test_majority_answer_picks_largest_cluster():
    assert majority_answer([A, B, B, FAIL]) == 1


def test_majority_tie_goes_to_greedy():
    assert majority_answer([A, B]) == 0


def test_majority_none_when_nothing_executes():
    assert majority_answer([FAIL, FAIL]) is None


def test_auc_perfect_reversed_and_tied():
    assert auc([0.9, 0.8, 0.2, 0.1], [True, True, False, False]) == 1.0
    assert auc([0.1, 0.2, 0.8, 0.9], [True, True, False, False]) == 0.0
    assert auc([0.5, 0.5], [True, False]) == 0.5


def test_auc_needs_both_classes():
    with pytest.raises(ValueError):
        auc([0.5, 0.6], [True, True])


def test_hanley_mcneil_is_zero_at_perfect_auc_and_positive_otherwise():
    assert hanley_mcneil_se(1.0, 10, 10) == 0.0
    assert hanley_mcneil_se(0.8, 30, 40) > 0.0


def test_wilson_known_value_and_edges():
    lo, hi = wilson_interval(50, 100)
    assert lo == pytest.approx(0.4038, abs=1e-3)
    assert hi == pytest.approx(0.5962, abs=1e-3)
    assert wilson_interval(0, 0) == (0.0, 1.0)
    lo, hi = wilson_interval(0, 10)
    assert lo == 0.0 and 0 < hi < 0.35


def test_accuracy_at_coverage_thresholds():
    items = [(4, 4, True), (2, 4, False), (1, 4, False)]
    strict = accuracy_at_coverage(items, 1.0)
    assert (strict["n_kept"], strict["accuracy"], strict["coverage"]) == (1, 1.0, round(1 / 3, 4))
    half = accuracy_at_coverage(items, 0.5)
    assert (half["n_kept"], half["accuracy"]) == (2, 0.5)
    none_kept = accuracy_at_coverage([(1, 4, True)], 1.0)
    assert none_kept["accuracy"] is None and none_kept["accuracy_ci95"] is None


def test_mcnemar_exact():
    assert mcnemar_exact_p(3, 3) == 1.0
    assert mcnemar_exact_p(0, 5) == pytest.approx(0.0625)
    assert mcnemar_exact_p(0, 0) == 1.0


def _rec(hits, n, greedy, majority):
    return {
        "agreement_hits": hits,
        "n_answers": n,
        "greedy_correct": greedy,
        "majority_correct": majority,
    }


def test_analyze_items_report_shape_and_values():
    items = [
        _rec(4, 4, True, True),
        _rec(4, 4, True, True),
        _rec(1, 4, False, True),
        _rec(2, 4, False, False),
    ]
    report = analyze_items(items)
    assert report["n"] == 4 and report["greedy_correct"] == 2
    assert report["auc"]["auc"] == 1.0
    assert [c["rule"] for c in report["coverage"]] == [
        "agreement == 1.0",
        "agreement >= 0.67",
        "agreement >= 0.5",
    ]
    mv = report["majority_vote"]
    assert mv["majority_correct"] == 3
    assert (mv["greedy_only_correct"], mv["majority_only_correct"]) == (0, 1)


def test_analyze_items_single_class_has_no_auc():
    report = analyze_items([_rec(4, 4, True, True), _rec(4, 4, True, True)])
    assert report["auc"] is None


def test_analyze_items_rejects_empty():
    with pytest.raises(ValueError):
        analyze_items([])


# ---------------------------------------------------------------- runner helpers (no DB)


class _FakeResult:
    def __init__(self, rows):
        self.rows = rows


def test_execute_answer_no_json_and_guard_refusal_skip_the_database():
    from t2sql.core.config import REPO_ROOT
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.dictionary import load_dictionary

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    kwargs = {
        "dialect": get_dialect(profile.dialect),
        "allowed_tables": set(dictionary.tables),
        "blocked_columns": dictionary.blocked_columns(),
    }
    answer, status = rc.execute_answer(None, None, kwargs)
    assert (answer.rows, status) == (None, "no_json")
    answer, status = rc.execute_answer(None, "DELETE FROM orders", kwargs)
    assert (answer.rows, status) == (None, "guard")


def test_execute_answer_ok_path_uses_guard_then_run_guarded(monkeypatch):
    seen = {}

    def fake_run(conn, sql):
        seen["sql"] = sql
        return _FakeResult([[1, "x"], [2, "y"]])

    from t2sql.core.config import REPO_ROOT
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.dictionary import load_dictionary

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    kwargs = {
        "dialect": get_dialect(profile.dialect),
        "allowed_tables": set(dictionary.tables),
        "blocked_columns": dictionary.blocked_columns(),
    }
    monkeypatch.setattr(rc, "run_guarded", fake_run)
    table = sorted(dictionary.tables)[0]
    answer, status = rc.execute_answer(object(), f"SELECT COUNT(*) FROM {table}", kwargs)
    assert status == "ok"
    assert answer.rows == ((1, "x"), (2, "y"))
    assert "LIMIT" in seen["sql"].upper()  # the Guard added the row limit before execution


def test_read_partial_roundtrip(tmp_path):
    path = tmp_path / "p.jsonl"
    path.write_text(
        json.dumps({rc.HEADER_KEY: {"n_samples": 3}})
        + "\n"
        + json.dumps({"id": "a_01", "agreement_hits": 4})
        + "\n",
        encoding="utf-8",
    )
    header, done = rc.read_partial(path)
    assert header == {"n_samples": 3}
    assert set(done) == {"a_01"}


def test_analyze_cli_reads_final_json(tmp_path, capsys):
    path = tmp_path / "r.json"
    path.write_text(
        json.dumps(
            {
                "items": [
                    _rec(4, 4, True, True),
                    _rec(1, 4, False, False),
                ]
            }
        ),
        encoding="utf-8",
    )
    assert rc.main(["--analyze", str(path)]) == 0
    assert '"auc"' in capsys.readouterr().out


def test_test_split_is_refused():
    with pytest.raises(SystemExit):
        rc.main(["--split", "test"])
