"""Units and metric-source checks: one flagged and one passing SQL per rule, plus limits."""

from __future__ import annotations

from t2sql.validation.units_check import check_units


def codes(sql: str, columns: list[str], question: str) -> set[str]:
    return {f.code for f in check_units(sql, columns, [], question)}


# ---- money_in_cents ------------------------------------------------------------------------
def test_money_in_cents_flags_raw_cents_under_dollar_name():
    sql = "SELECT SUM(amount_cents) AS revenue FROM payments WHERE status = 'succeeded'"
    assert codes(sql, ["revenue"], "What is total revenue?") == {"money_in_cents"}


def test_money_in_cents_passes_when_divided_by_100():
    sql = "SELECT SUM(amount_cents) / 100.0 AS revenue FROM payments WHERE status = 'succeeded'"
    assert codes(sql, ["revenue"], "What is total revenue?") == set()


def test_money_in_cents_passes_when_multiplied_by_point_01():
    sql = "SELECT SUM(mrr_cents) * 0.01 AS mrr_dollars FROM subscriptions"
    assert codes(sql, ["mrr_dollars"], "What is our MRR?") == set()


def test_money_in_cents_silent_when_question_asks_for_cents():
    sql = "SELECT SUM(amount_cents) AS revenue FROM payments"
    assert codes(sql, ["revenue"], "What is total revenue in cents?") == set()


def test_money_in_cents_silent_for_cents_named_output():
    sql = "SELECT SUM(amount_cents) AS revenue_cents FROM payments"
    assert codes(sql, ["revenue_cents"], "What is total revenue?") == set()


def test_money_in_cents_ignores_intermediate_cte_names():
    sql = (
        "WITH paid AS (SELECT SUM(amount_cents) AS revenue FROM payments) "
        "SELECT revenue / 100.0 AS total FROM paid"
    )
    assert codes(sql, ["total"], "What is total revenue?") == set()


def test_money_in_cents_silent_for_non_money_column():
    sql = "SELECT SUM(amount_cents) AS total_rows FROM payments"
    assert codes(sql, ["total_rows"], "How many payments?") == set()


def test_unparseable_sql_gives_no_units_flags():
    assert check_units("SELEC broken", ["revenue"], [], "What is revenue?") == []


def test_empty_sql_gives_no_units_flags():
    assert check_units("", [], [], "What is revenue?") == []


# ---- single_revenue_source -----------------------------------------------------------------
REVENUE_Q = "What is our total revenue this month?"


def test_single_revenue_source_flags_order_only_join():
    sql = (
        "SELECT SUM(p.amount_cents) / 100.0 AS revenue FROM payments p "
        "JOIN orders o ON p.order_id = o.id WHERE p.status = 'succeeded'"
    )
    assert codes(sql, ["revenue"], REVENUE_Q) == {"single_revenue_source"}


def test_single_revenue_source_flags_invoice_only_filter():
    sql = (
        "SELECT SUM(p.amount_cents) / 100.0 AS revenue FROM payments p "
        "WHERE p.invoice_id IS NOT NULL AND p.status = 'succeeded'"
    )
    assert codes(sql, ["revenue"], REVENUE_Q) == {"single_revenue_source"}


def test_single_revenue_source_passes_when_both_sources_are_used():
    sql = (
        "SELECT SUM(p.amount_cents) / 100.0 AS revenue FROM payments p "
        "LEFT JOIN orders o ON p.order_id = o.id "
        "LEFT JOIN invoices i ON p.invoice_id = i.id WHERE p.status = 'succeeded'"
    )
    assert codes(sql, ["revenue"], REVENUE_Q) == set()


def test_single_revenue_source_silent_for_scoped_invoice_question():
    sql = (
        "SELECT SUM(p.amount_cents) / 100.0 AS invoice_revenue FROM payments p "
        "WHERE p.invoice_id IS NOT NULL AND p.status = 'succeeded'"
    )
    assert codes(sql, ["invoice_revenue"], "What is invoice revenue?") == set()


def test_single_revenue_source_silent_when_no_source_key_is_used():
    sql = "SELECT SUM(amount_cents) / 100.0 AS revenue FROM payments WHERE status = 'succeeded'"
    assert codes(sql, ["revenue"], REVENUE_Q) == set()


def test_single_revenue_source_silent_when_question_is_not_about_revenue():
    sql = "SELECT COUNT(*) AS n FROM payments p JOIN orders o ON p.order_id = o.id"
    assert codes(sql, ["n"], "How many payments were made?") == set()


def test_single_revenue_source_silent_for_mrr_question():
    sql = (
        "SELECT SUM(mrr_cents) / 100.0 AS mrr FROM subscriptions "
        "WHERE status IN ('active', 'past_due')"
    )
    assert codes(sql, ["mrr"], "What is revenue from MRR?") == set()


# ---- mrr_active_only -----------------------------------------------------------------------
MRR_Q = "What is our MRR right now?"


def test_mrr_active_only_flags_active_filter():
    sql = "SELECT SUM(mrr_cents) / 100.0 AS mrr FROM subscriptions WHERE status = 'active'"
    assert codes(sql, ["mrr"], MRR_Q) == {"mrr_active_only"}


def test_mrr_active_only_flags_in_list_with_only_active():
    sql = "SELECT SUM(mrr_cents) / 100.0 AS mrr FROM subscriptions WHERE status IN ('active')"
    assert codes(sql, ["mrr"], MRR_Q) == {"mrr_active_only"}


def test_mrr_active_only_passes_with_past_due_included():
    sql = (
        "SELECT SUM(mrr_cents) / 100.0 AS mrr FROM subscriptions "
        "WHERE status IN ('active', 'past_due')"
    )
    assert codes(sql, ["mrr"], MRR_Q) == set()


def test_mrr_active_only_silent_when_question_does_not_mention_mrr():
    sql = "SELECT COUNT(*) AS n FROM subscriptions WHERE status = 'active'"
    assert codes(sql, ["n"], "How many active subscriptions?") == set()


def test_mrr_active_only_silent_when_status_filter_is_unclear():
    sql = (
        "SELECT SUM(mrr_cents) / 100.0 AS mrr FROM subscriptions s "
        "WHERE s.status = 'active' OR s.status = 'trialing'"
    )
    # Allowed set is {active, trialing}, not {active}: not flagged.
    assert codes(sql, ["mrr"], MRR_Q) == set()


# ---- guards added after the first dev pass (see docs/audit/auditor/C1-trust.md) -------------
def test_money_in_cents_silent_for_cents_ratio():
    sql = (
        "SELECT ROUND(SUM(CASE WHEN plan_tier = 'enterprise' THEN mrr_cents ELSE 0 END) * 100.0 "
        "/ NULLIF(SUM(mrr_cents), 0), 1) AS enterprise_mrr_pct FROM subscriptions "
        "WHERE status IN ('active', 'past_due')"
    )
    assert codes(sql, ["enterprise_mrr_pct"], "What share of MRR is enterprise?") == set()


def test_money_in_cents_silent_for_percent_question_even_without_ratio():
    sql = "SELECT SUM(amount_cents) AS revenue_pct FROM payments"
    assert codes(sql, ["revenue_pct"], "What percent of revenue is card?") == set()


def test_single_revenue_source_ignores_key_used_only_inside_a_case_split():
    sql = (
        "SELECT ROUND(100.0 * SUM(CASE WHEN p.invoice_id IS NOT NULL THEN p.amount_cents ELSE 0 "
        "END) / NULLIF(SUM(p.amount_cents), 0), 2) AS pct FROM payments p "
        "WHERE p.status = 'succeeded'"
    )
    assert codes(sql, ["pct"], "What percentage of revenue comes from invoices?") == set()


def test_mrr_active_only_silent_when_question_names_active_population():
    sql = (
        "SELECT plan_tier, AVG(mrr_cents) / 100.0 AS avg_mrr_dollars FROM subscriptions "
        "WHERE status = 'active' GROUP BY plan_tier"
    )
    q = "What is the average MRR per active subscription, by plan tier?"
    assert codes(sql, ["plan_tier", "avg_mrr_dollars"], q) == set()
