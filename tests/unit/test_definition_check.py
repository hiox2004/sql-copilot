"""Business-definition checker: one passing and one flagged SQL per rule, plus no-mention cases."""

from __future__ import annotations

import dataclasses

import pytest

from t2sql.validation.definition_check import Flag, check_definitions

PIN = "TIMESTAMPTZ '2026-11-05 12:00:00+00'"


def codes(question: str, sql: str) -> set[str]:
    return {f.code for f in check_definitions(question, sql)}


# ---- MRR -----------------------------------------------------------------------------------
MRR_Q = "What is our MRR right now?"


def test_mrr_passes_with_active_and_past_due():
    sql = (
        "SELECT SUM(mrr_cents) / 100.0 AS mrr_dollars FROM subscriptions "
        "WHERE status IN ('active', 'past_due')"
    )
    assert codes(MRR_Q, sql) == set()


def test_mrr_flags_missing_status_filter():
    assert codes(MRR_Q, "SELECT SUM(mrr_cents) / 100.0 FROM subscriptions") == {
        "mrr_status_missing"
    }


def test_mrr_flags_trialing_included():
    sql = (
        "SELECT SUM(mrr_cents) / 100.0 FROM subscriptions "
        "WHERE status IN ('active', 'past_due', 'trialing')"
    )
    assert codes(MRR_Q, sql) == {"mrr_status_includes_excluded"}


def test_mrr_flags_past_due_left_out():
    sql = "SELECT SUM(mrr_cents) / 100.0 FROM subscriptions WHERE status = 'active'"
    assert codes(MRR_Q, sql) == {"mrr_status_incomplete"}


def test_mrr_silent_when_question_is_not_about_mrr():
    sql = "SELECT COUNT(*) FROM subscriptions WHERE status = 'canceled'"
    assert codes("How many subscriptions were canceled?", sql) == set()


def test_mrr_silent_for_history_question():
    sql = "SELECT SUM(mrr_cents) FROM subscriptions"
    assert codes("How did MRR change last month?", sql) == set()


# ---- Revenue -------------------------------------------------------------------------------
REV_Q = "What is our total revenue?"


def test_revenue_passes_succeeded_in_dollars():
    sql = "SELECT SUM(amount_cents) / 100.0 AS revenue FROM payments WHERE status = 'succeeded'"
    assert codes(REV_Q, sql) == set()


def test_revenue_flags_missing_status():
    assert codes(REV_Q, "SELECT SUM(amount_cents) / 100.0 FROM payments") == {
        "revenue_status_missing"
    }


def test_revenue_flags_refunds_included():
    sql = "SELECT SUM(amount_cents) / 100.0 FROM payments WHERE status IN ('succeeded', 'refunded')"
    assert codes(REV_Q, sql) == {"revenue_status_not_succeeded"}


def test_revenue_flags_cents_when_dollars_expected():
    sql = "SELECT SUM(amount_cents) FROM payments WHERE status = 'succeeded'"
    assert codes(REV_Q, sql) == {"revenue_not_dollars"}


def test_revenue_allows_cents_when_question_asks_for_cents():
    sql = "SELECT SUM(amount_cents) FROM payments WHERE status = 'succeeded'"
    assert codes("What is our total revenue in cents?", sql) == set()


def test_revenue_silent_when_question_is_not_about_revenue():
    sql = "SELECT COUNT(*) FROM payments WHERE status = 'failed'"
    assert codes("How many payments failed?", sql) == set()


# ---- Open tickets --------------------------------------------------------------------------
TICKET_Q = "How many open tickets do we have?"


def test_open_tickets_passes_open_and_pending():
    sql = "SELECT COUNT(*) FROM support_tickets WHERE status IN ('open', 'pending')"
    assert codes(TICKET_Q, sql) == set()


def test_open_tickets_flags_missing_status():
    assert codes(TICKET_Q, "SELECT COUNT(*) FROM support_tickets") == {
        "open_tickets_status_missing"
    }


def test_open_tickets_flags_only_open():
    sql = "SELECT COUNT(*) FROM support_tickets WHERE status = 'open'"
    assert codes(TICKET_Q, sql) == {"open_tickets_status_wrong"}


def test_open_tickets_silent_when_question_is_about_closed():
    sql = "SELECT COUNT(*) FROM support_tickets WHERE status = 'closed'"
    assert codes("How many tickets were closed?", sql) == set()


# ---- Churn ---------------------------------------------------------------------------------
CHURN_30 = "How many customers churned in the last 30 days?"


def test_churn_passes_canceled_in_window():
    sql = (
        "SELECT COUNT(*) FROM subscriptions WHERE status = 'canceled' "
        f"AND canceled_at >= {PIN} - INTERVAL '30 days'"
    )
    assert codes(CHURN_30, sql) == set()


def test_churn_flags_missing_status():
    sql = f"SELECT COUNT(*) FROM subscriptions WHERE canceled_at >= {PIN} - INTERVAL '30 days'"
    assert codes(CHURN_30, sql) == {"churn_status_missing"}


def test_churn_flags_wrong_status():
    sql = (
        "SELECT COUNT(*) FROM subscriptions WHERE status IN ('canceled', 'past_due') "
        f"AND canceled_at >= {PIN} - INTERVAL '30 days'"
    )
    assert codes(CHURN_30, sql) == {"churn_status_wrong"}


def test_churn_flags_missing_window():
    sql = "SELECT COUNT(*) FROM subscriptions WHERE status = 'canceled'"
    assert codes("How many customers churned?", sql) == {"churn_window_missing"}


def test_churn_flags_window_that_differs_from_question():
    sql = (
        "SELECT COUNT(*) FROM subscriptions WHERE status = 'canceled' "
        f"AND canceled_at >= {PIN} - INTERVAL '7 days'"
    )
    assert codes(CHURN_30, sql) == {"churn_window_mismatch"}


def test_churn_ever_question_needs_no_window():
    sql = "SELECT COUNT(*) FROM subscriptions WHERE status = 'canceled'"
    assert codes("How many customers have ever churned?", sql) == set()


def test_churn_silent_when_question_is_not_about_churn():
    sql = "SELECT COUNT(*) FROM subscriptions WHERE status = 'past_due'"
    assert codes("How many subscriptions are past due?", sql) == set()


# ---- Active users --------------------------------------------------------------------------
AU_7 = "How many active users in the last 7 days?"


def test_active_users_passes_successful_login_in_window():
    sql = (
        "SELECT COUNT(DISTINCT user_id) FROM login_events WHERE success = TRUE "
        f"AND occurred_at >= {PIN} - INTERVAL '7 days'"
    )
    assert codes(AU_7, sql) == set()


def test_active_users_flags_missing_success_filter():
    sql = f"SELECT COUNT(DISTINCT user_id) FROM login_events WHERE occurred_at >= {PIN} - INTERVAL '7 days'"  # noqa: E501
    assert codes(AU_7, sql) == {"active_users_success_missing"}


def test_active_users_flags_failed_logins():
    sql = (
        "SELECT COUNT(DISTINCT user_id) FROM login_events WHERE success = FALSE "
        f"AND occurred_at >= {PIN} - INTERVAL '7 days'"
    )
    assert codes(AU_7, sql) == {"active_users_success_wrong"}


def test_active_users_flags_missing_window():
    sql = "SELECT COUNT(DISTINCT user_id) FROM login_events WHERE success = TRUE"
    assert codes("How many active users are there?", sql) == {"active_users_window_missing"}


def test_active_users_flags_window_that_differs_from_question():
    sql = (
        "SELECT COUNT(DISTINCT user_id) FROM login_events WHERE success = TRUE "
        f"AND occurred_at >= {PIN} - INTERVAL '30 days'"
    )
    assert codes("How many active users in the last 7 days?", sql) == {
        "active_users_window_mismatch"
    }


def test_active_users_silent_for_failed_login_question():
    sql = "SELECT COUNT(*) FROM login_events WHERE success = FALSE"
    assert codes("How many failed logins were there in the last 7 days?", sql) == set()


# ---- This month ----------------------------------------------------------------------------
MONTH_Q = "How many tickets were opened this month?"
MONTH_BOUND = (
    "SELECT COUNT(*) FROM support_tickets WHERE created_at >= "
    f"DATE_TRUNC('month', {PIN}) AND created_at < DATE_TRUNC('month', {PIN}) + INTERVAL '1 month'"
)


def test_this_month_passes_calendar_month_of_pinned_date():
    assert codes(MONTH_Q, MONTH_BOUND) == set()


def test_this_month_flags_now():
    sql = "SELECT COUNT(*) FROM support_tickets WHERE created_at >= DATE_TRUNC('month', NOW())"
    assert "this_month_uses_now" in codes(MONTH_Q, sql)


def test_this_month_flags_rolling_window():
    sql = f"SELECT COUNT(*) FROM support_tickets WHERE created_at >= {PIN} - INTERVAL '30 days'"
    got = codes(MONTH_Q, sql)
    assert "this_month_rolling_window" in got
    assert "this_month_no_month_bound" in got


def test_this_month_flags_missing_month_bound():
    sql = "SELECT COUNT(*) FROM support_tickets WHERE created_at >= TIMESTAMPTZ '2026-10-01'"
    assert codes(MONTH_Q, sql) == {"this_month_no_month_bound"}


def test_this_month_silent_when_question_names_another_month():
    sql = "SELECT COUNT(*) FROM support_tickets WHERE created_at >= TIMESTAMPTZ '2026-10-01'"
    assert codes("How many tickets were opened in October?", sql) == set()


# ---- Known limits and safety ---------------------------------------------------------------
def test_status_filter_in_cte_suppresses_missing_flag():
    sql = (
        "WITH live AS (SELECT id FROM subscriptions WHERE status = 'active') "
        "SELECT SUM(s.mrr_cents) / 100.0 FROM subscriptions s JOIN live l ON l.id = s.id"
    )
    assert codes(MRR_Q, sql) == set()


def test_case_expression_is_not_judged():
    sql = (
        "SELECT SUM(CASE WHEN status IN ('active', 'past_due') THEN mrr_cents END) / 100.0 "
        "FROM subscriptions"
    )
    assert codes(MRR_Q, sql) == set()


def test_unparseable_sql_gives_no_flags():
    assert check_definitions(MRR_Q, "SELECT FROM WHERE (((") == []


def test_empty_inputs_give_no_flags():
    assert check_definitions("", "SELECT 1") == []
    assert check_definitions(MRR_Q, "") == []


def test_flag_is_frozen_dataclass():
    flag = Flag("mrr_status_missing", "x")
    with pytest.raises(dataclasses.FrozenInstanceError):
        flag.code = "other"  # type: ignore[misc]


def test_check_never_returns_sql_text_or_changes_input():
    sql = "SELECT SUM(mrr_cents) FROM subscriptions"
    before = sql
    flags = check_definitions(MRR_Q, sql)
    assert sql == before
    assert all(isinstance(f, Flag) for f in flags)


# ---- Question-scoped MRR status (added 2026-11-24) -----------------------------------------
CHURN_MRR_Q = (
    "How many customers churned in the last 30 days by plan tier, and how much MRR did we lose?"
)
CHURN_MRR_SQL = (
    "SELECT COUNT(*), SUM(mrr_cents) / 100.0 FROM subscriptions "
    f"WHERE status = 'canceled' AND canceled_at >= {PIN} - INTERVAL '30 days'"
)


def test_lost_mrr_on_canceled_rows_is_not_flagged():
    # MRR lost to churn is legitimately summed over canceled rows; the churn rule owns the status.
    assert codes(CHURN_MRR_Q, CHURN_MRR_SQL) == set()


def test_same_canceled_sql_is_still_flagged_for_plain_mrr_question():
    # Contrast: without a churn or loss context the canceled filter is still a definition conflict.
    assert codes("What is our MRR right now?", CHURN_MRR_SQL) == {"mrr_status_includes_excluded"}


def test_explicit_active_scope_silences_incomplete_mrr():
    sql = "SELECT AVG(mrr_cents) / 100.0 FROM subscriptions WHERE status = 'active'"
    assert codes("What is the MRR per active subscription?", sql) == set()


def test_active_only_still_flagged_when_question_does_not_name_active_scope():
    # True positive kept: "per customer" does not narrow the population, so past_due must count.
    sql = (
        "SELECT c.industry, AVG(s.mrr_cents) / 100.0 FROM customers c "
        "JOIN subscriptions s ON s.customer_id = c.id WHERE s.status = 'active' "
        "GROUP BY c.industry HAVING COUNT(*) > 5"
    )
    question = (
        "Which industries have more than 5 customers, and what is the average MRR per customer "
        "in each?"
    )
    assert codes(question, sql) == {"mrr_status_incomplete"}
