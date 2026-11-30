"""Unit tests for t2sql.validation.sanity: a positive and a negative case for each flag."""

from decimal import Decimal

import pytest

from t2sql.validation import sanity
from t2sql.validation.sanity import ROW_CAP, Flag, check_result


def codes(flags: list[Flag]) -> set[str]:
    return {flag.code for flag in flags}


def test_empty_result_fires_on_zero_rows():
    assert codes(check_result("How many?", ["n"], [])) == {"empty_result"}


def test_empty_result_silent_when_rows_exist():
    assert "empty_result" not in codes(check_result("How many?", ["n"], [(3,)]))


def test_all_null_fires_when_every_cell_is_none():
    assert codes(check_result("q", ["a", "b"], [(None, None), (None, None)])) == {"all_null"}


def test_all_null_silent_with_one_value():
    assert "all_null" not in codes(check_result("q", ["a", "b"], [(None, None), (None, 4)]))


def test_hit_row_cap_fires_at_cap():
    rows = [(i,) for i in range(ROW_CAP)]
    assert "hit_row_cap" in codes(check_result("List users", ["id"], rows))


def test_hit_row_cap_silent_below_cap():
    rows = [(i,) for i in range(ROW_CAP - 1)]
    assert "hit_row_cap" not in codes(check_result("List users", ["id"], rows))


def test_single_cell_zero_fires_on_zero_int_and_decimal():
    assert "single_cell_zero" in codes(check_result("Total?", ["total"], [(0,)]))
    assert "single_cell_zero" in codes(check_result("Total?", ["total"], [(Decimal("0.00"),)]))


def test_single_cell_zero_silent_on_nonzero_or_text():
    assert "single_cell_zero" not in codes(check_result("Total?", ["total"], [(5,)]))
    assert "single_cell_zero" not in codes(check_result("Total?", ["status"], [("0",)]))
    assert "single_cell_zero" not in codes(check_result("Total?", ["a", "b"], [(0, 0)]))


def test_negative_amount_fires_on_negative_revenue_column():
    flags = check_result(
        "Revenue by month", ["month", "revenue_usd"], [("2026-10", -40.0), ("2026-09", 10.0)]
    )
    assert codes(flags) == {"negative_amount"}


def test_negative_amount_silent_for_negative_non_amount_column():
    flags = check_result("Change in users", ["delta_users"], [(-4,), (2,)])
    assert "negative_amount" not in codes(flags)


def test_negative_amount_silent_for_nonnegative_amounts():
    assert "negative_amount" not in codes(check_result("Spend", ["total"], [(0,), (12.5,)]))


def test_huge_scale_fires_on_big_single_number():
    assert "huge_scale" in codes(check_result("Total ever?", ["total"], [(2_000_000_000,)]))


def test_huge_scale_silent_on_moderate_single_number():
    assert "huge_scale" not in codes(check_result("Total ever?", ["total"], [(5_000_000,)]))


def test_huge_scale_cents_vs_dollars_when_question_says_dollars():
    flags = check_result(
        "What is revenue in dollars?",
        ["month", "amount_cents"],
        [("2026-10", 250_000_000), ("2026-09", 1_000)],
    )
    cents = [f for f in flags if f.code == "huge_scale"]
    assert len(cents) == 1
    assert "possible cents vs dollars" in cents[0].message


def test_huge_scale_cents_column_silent_when_question_does_not_mention_dollars():
    flags = check_result("What is revenue?", ["amount_cents"], [(250_000_000,), (1_000,)])
    assert "huge_scale" not in codes(flags)


def test_huge_scale_cents_column_silent_when_values_are_small():
    flags = check_result("Revenue in $?", ["amount_cents"], [(120_000,), (900,)])
    assert "huge_scale" not in codes(flags)


def test_duplicate_rows_fires_on_many_copies_without_each_or_every():
    rows = [("active",)] * 10 + [("trial",)] * 2
    assert "duplicate_rows" in codes(check_result("List the statuses seen", ["status"], rows))


def test_duplicate_rows_silent_when_question_says_each():
    rows = [("active",)] * 10
    assert "duplicate_rows" not in codes(
        check_result("Count per plan, for each plan", ["plan"], rows)
    )
    assert "duplicate_rows" not in codes(check_result("Show every order status", ["status"], rows))


def test_duplicate_rows_silent_for_few_copies_or_small_share():
    assert "duplicate_rows" not in codes(check_result("List statuses", ["s"], [("a",)] * 3))
    distinct_plus_dupes = [(i,) for i in range(100)] + [(0,)] * 6
    assert "duplicate_rows" not in codes(check_result("List ids", ["id"], distinct_plus_dupes))


def test_duplicate_rows_handles_list_rows():
    rows = [["x", 1]] * 8
    assert "duplicate_rows" in codes(check_result("List pairs", ["a", "b"], rows))


def test_clean_result_has_no_flags():
    flags = check_result("How many active customers?", ["n"], [(42,)])
    assert flags == []


def test_flag_is_frozen_dataclass():
    flag = Flag("empty_result", "x")
    with pytest.raises(AttributeError):
        flag.code = "other"  # type: ignore[misc]


def test_thresholds_are_module_constants():
    assert sanity.ROW_CAP == 1000
    assert sanity.HUGE_SCALAR == 1e9
    assert sanity.CENTS_COLUMN_MAX == 1e8
