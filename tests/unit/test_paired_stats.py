"""Hand-computed cases for the paired comparison statistics."""

import pytest

from t2sql.core.paired_stats import (
    failure_class,
    flip_counts,
    mcnemar_exact_p,
    paired_bootstrap_ci,
    paired_compare,
    percentile,
)


def test_failure_class_correct_and_stage_levels():
    assert failure_class({"match": True, "stage": "match"}) == "correct"
    assert failure_class({"match": False, "stage": "json"}) == "json_failure"
    assert failure_class({"match": False, "stage": "guard"}) == "guard_reject"
    assert failure_class({"match": False, "stage": "wrong_rows"}) == "wrong_rows"


def test_failure_class_exec_splits_by_postgres_message():
    col = {"stage": "exec", "error_text": 'column "org_id" does not exist'}
    tab = {"stage": "exec", "error_text": 'relation "sales_reps" does not exist'}
    other = {"stage": "exec", "error_text": "canceling statement due to statement timeout"}
    assert failure_class(col) == "invented_column"
    assert failure_class(tab) == "invented_table"
    assert failure_class(other) == "other_error"


def test_failure_class_undefined_column_wording():
    assert failure_class({"stage": "exec", "error": "ERROR: undefined column x"}) == (
        "invented_column"
    )


def test_failure_class_error_text_falls_back_to_first_error():
    rec = {"stage": "exec", "error_text": "", "first_error": 'column "a" does not exist'}
    assert failure_class(rec) == "invented_column"


def test_failure_class_missing_keys_do_not_crash():
    assert failure_class({}) == "unknown"
    assert failure_class({"match": False}) == "unknown"
    assert failure_class({"stage": "exec"}) == "other_error"


def test_flip_counts_only_changed_items():
    a = ["invented_column", "correct", "invented_column", "wrong_rows"]
    b = ["correct", "correct", "invented_column", "correct"]
    flips = flip_counts(a, b)
    assert flips[("invented_column", "correct")] == 1
    assert flips[("wrong_rows", "correct")] == 1
    assert sum(flips.values()) == 2


def test_flip_counts_rejects_length_mismatch():
    with pytest.raises(ValueError):
        flip_counts(["correct"], [])


def test_percentile_nearest_rank():
    values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    assert percentile(values, 0.5) == 5.0
    assert percentile(values, 0.95) == 10.0
    assert percentile([3.0], 0.95) == 3.0
    with pytest.raises(ValueError):
        percentile([], 0.5)


def test_mcnemar_b10_c2_matches_hand_computation():
    # n=12, k=2: P(X<=2) = (1 + 12 + 66) / 4096 = 79/4096; two-sided = 2x = 0.0385742...
    assert mcnemar_exact_p(10, 2) == pytest.approx(158 / 4096)
    assert mcnemar_exact_p(10, 2) == pytest.approx(0.0386, abs=1e-4)


def test_mcnemar_is_symmetric():
    assert mcnemar_exact_p(2, 10) == mcnemar_exact_p(10, 2)


def test_mcnemar_b_equals_c_gives_one():
    assert mcnemar_exact_p(3, 3) == 1.0
    assert mcnemar_exact_p(0, 0) == 1.0


def test_mcnemar_empty_discordant_gives_one():
    assert mcnemar_exact_p(0, 0) == 1.0


def test_mcnemar_one_sided_extreme_small_n():
    # n=5, k=0: 2 * (1/32) = 0.0625
    assert mcnemar_exact_p(0, 5) == pytest.approx(0.0625)
    # n=8, k=1: 2 * (1 + 8) / 256 = 0.0703125
    assert mcnemar_exact_p(1, 7) == pytest.approx(0.0703125)


def test_mcnemar_rejects_negative_counts():
    with pytest.raises(ValueError):
        mcnemar_exact_p(-1, 2)


def test_bootstrap_is_deterministic_for_same_seed():
    a = [True, False, True, True, False, False, True, False] * 5
    b = [True, True, False, True, True, False, True, True] * 5
    assert paired_bootstrap_ci(a, b, resamples=2000) == paired_bootstrap_ci(a, b, resamples=2000)


def test_bootstrap_identical_runs_give_zero_interval():
    a = [True, False, True, False]
    assert paired_bootstrap_ci(a, a, resamples=500) == (0.0, 0.0)


def test_bootstrap_constant_improvement_gives_exact_interval():
    a = [False] * 10
    b = [True] * 10
    assert paired_bootstrap_ci(a, b, resamples=500) == (1.0, 1.0)


def test_bootstrap_rejects_mismatched_lengths():
    with pytest.raises(ValueError):
        paired_bootstrap_ci([True], [True, False], resamples=10)


def test_compare_counts_discordant_pairs_and_net_gain():
    a = [True, True, True, False, False, False]
    b = [True, False, False, True, True, False]
    res = paired_compare(a, b)
    assert res.n == 6
    assert res.acc_a == pytest.approx(0.5)
    assert res.acc_b == pytest.approx(0.5)
    assert res.b == 2  # A right, B wrong (items 2, 3)
    assert res.c == 2  # A wrong, B right (items 4, 5)
    assert res.net_gain == 0
    assert res.p_value == 1.0
    assert res.verdict == "noise"


def test_compare_b10_c2_p_value_and_net_gain():
    a = [True] * 10 + [False] * 2 + [False] * 4
    b = [False] * 10 + [True] * 2 + [False] * 4
    res = paired_compare(a, b)
    assert (res.b, res.c) == (10, 2)
    assert res.net_gain == -8
    assert res.p_value == pytest.approx(0.0386, abs=1e-4)
    # p < 0.05 and the bootstrap CI (about -0.9 to -0.1 pts of diff) excludes 0: A better.
    assert res.p_value < 0.05
    assert res.ci_high < 0
    assert res.verdict == "A better"


def test_verdict_noise_when_ci_spans_zero_even_if_p_small():
    res = paired_compare([True] * 10, [True] * 10)
    assert res.verdict == "noise"
