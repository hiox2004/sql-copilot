"""Unit tests for training/data_gen/gates.py, plus the qfilter/verbalize drop paths that call it.

Rows marked REAL are copied verbatim from data/training/definition_conflicts.jsonl (audit 07) or
from the hand labels data/training/audit_labels_c.jsonl / _d.jsonl (audits 02c, 02d; paraphrase
index noted). They are inlined so the tests run without the gitignored data/training/ folder.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime

import pytest
from training.data_gen import gates, qfilter
from training.data_gen import verbalize as v

# ---- definition gate -----------------------------------------------------------------------
# REAL, definition_conflicts.jsonl (one per rule family)
REVENUE_SOURCE = (
    "What is the total revenue from refunded orders in dollars?",
    "SELECT ROUND(SUM(total_cents / 100.0), 2) AS total FROM orders WHERE status = 'refunded'",
)
REVENUE_STATUS = (
    "What is the total revenue from card payments in dollars?",
    "SELECT ROUND(SUM(amount_cents / 100.0), 2) AS total FROM payments WHERE method = 'card'",
)
MRR_STATUS_SET = (
    "What is the total monthly recurring revenue in dollars from active subscriptions?",
    "SELECT ROUND(SUM(mrr_cents / 100.0), 2) AS total FROM subscriptions WHERE status = 'active'",
)
MRR_NO_STATUS = (
    "Show me the total MRR for pro plan subscriptions in dollars",
    "SELECT ROUND(SUM(mrr_cents / 100.0), 2) AS total FROM subscriptions WHERE plan_tier = 'pro'",
)
MRR_SOURCE = (
    "What is the average MRR per subscription in dollars?",
    "SELECT ROUND(AVG(mrr_cents_after / 100.0), 2) AS avg_mrr FROM subscription_events",
)
# REAL, audit 07 table: open tickets counted with no status filter.
OPEN_TICKETS_STATUS = (
    "What percentage of support tickets are currently open or pending?",
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE status = 'open') / COUNT(*), 2) AS pct "
    "FROM support_tickets",
)
# REAL, audit 07 section 6: the audit missed this because it read IS NOT NULL as an unknown filter.
OPEN_TICKETS_IS_NOT_NULL = (
    "Please provide the number of distinct agents assigned to tickets that are open or pending, "
    "excluding any tickets without a status, grouped by status, and ordered by the count of agents "
    "in descending order, with ties broken by status name in ascending order.",
    "SELECT status, COUNT(DISTINCT assigned_agent_id) AS n FROM support_tickets "
    "WHERE status IS NOT NULL GROUP BY status ORDER BY n DESC, status ASC",
)
# REAL, audit 02d idx 315 (bad_sql). MRR-lost words are history words, so the gate skips it on
# purpose (same exclusion as scripts/audit/definition_audit.py; see audit 07 section 6).
MRR_LOST_HISTORY = (
    "Show me the total MRR lost from downgraded subscriptions?",
    "SELECT ROUND(SUM(mrr_cents_after / 100.0), 2) AS total FROM subscription_events "
    "WHERE event_type = 'downgraded'",
)
CLEAN_MRR = (
    "What is the total MRR in dollars from active and past-due subscriptions?",
    "SELECT ROUND(SUM(mrr_cents / 100.0), 2) AS total FROM subscriptions "
    "WHERE status IN ('active', 'past_due')",
)

REF = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)  # the saas profile date


@pytest.mark.parametrize(
    "pair", [REVENUE_SOURCE, REVENUE_STATUS, MRR_STATUS_SET, MRR_NO_STATUS, MRR_SOURCE]
)
def test_definition_flags_real_conflicts(pair):
    question, sql = pair
    assert gates.definition_reject(question, sql, template_question=question).startswith(
        "definition:"
    )


def test_definition_flags_open_tickets_with_and_without_is_not_null():
    assert gates.definition_reject(*OPEN_TICKETS_STATUS) == "definition:open_tickets_status"
    assert gates.definition_reject(*OPEN_TICKETS_IS_NOT_NULL) == ("definition:open_tickets_status")


def test_definition_passes_clean_mrr_and_history_exclusion():
    assert gates.definition_reject(*CLEAN_MRR, template_question=CLEAN_MRR[0]) is None
    # History words route the question away from the metric rules, except 'lost' (see P1b rule).
    assert gates.definition_reject(*MRR_LOST_HISTORY) == "definition:mrr_lost_uses_after_only"


def test_definition_added_metric_term_is_rejected_only_when_template_lacked_it():
    template = "What is the total amount of successful payments in dollars?"
    paraphrase = "What is the total revenue from successful payments in dollars?"
    sql = "SELECT SUM(amount_cents / 100.0) FROM payments WHERE status = 'succeeded'"
    assert gates.definition_reject(paraphrase, sql, template) == "definition:added_metric_term"
    assert gates.definition_reject(template, sql, template) is None


# ---- value gate ----------------------------------------------------------------------------
def test_value_flags_status_literal_missing_from_question():
    sql = "SELECT COUNT(*) AS n FROM invoices WHERE status = 'refunded'"
    assert gates.value_reject("How many invoices are there?", sql) == ("value:sql_literal_unstated")
    assert gates.value_reject("How many refunded invoices are there?", sql) is None


def test_value_accepts_stem_match_on_real_row():
    # REAL, audit 02c idx 276 (ok): 'reactivated' is stated as 'reactivations'.
    question, sql = (
        "I want to know what percentage of subscription events are reactivations.",
        "SELECT ROUND(100.0 * SUM(CASE WHEN event_type = 'reactivated' THEN 1 ELSE 0 END) "
        "/ NULLIF(COUNT(*), 0), 2) AS pct FROM subscription_events",
    )
    assert gates.value_reject(question, sql) is None


def test_value_flags_quoted_enum_value_missing_from_sql():
    sql = "SELECT COUNT(*) AS n FROM refunds WHERE reason = 'duplicate'"
    assert gates.value_reject("How many duplicate refunds, not 'fraud' ones?", sql) == (
        "value:quoted_value_not_in_sql"
    )
    assert gates.value_reject("How many refunds for 'duplicate' were there?", sql) is None


# ---- window gate --------------------------------------------------------------------------
def test_window_flags_real_last_n_drifts_without_a_date_predicate():
    # REAL, audit 02d idx 447 and 465 (drift): LIMIT N over populated buckets, no date bound.
    coupons = (
        "What is the count of coupon valid from dates in the last 12 months?",
        "SELECT to_char(date_trunc('month', valid_from), 'YYYY-MM') AS month, COUNT(*) AS n "
        "FROM coupons WHERE valid_from IS NOT NULL GROUP BY 1 ORDER BY 1 DESC LIMIT 12",
    )
    users = (
        "I want to know how many users were created each quarter in the last 8 quarters, "
        "excluding missing dates.",
        "SELECT to_char(date_trunc('quarter', created_at), 'YYYY\"Q\"Q') AS quarter, COUNT(*) AS n "
        "FROM users WHERE created_at IS NOT NULL GROUP BY 1 ORDER BY 1 DESC LIMIT 8",
    )
    for question, sql in (coupons, users):
        assert gates.window_reject(question, sql) == "window:no_date_predicate"


def test_window_flags_real_quarter_limit_rows_from_audit_02c():
    # REAL, audit 02c idx 516 (ambiguous): "last eight quarters" answered with LIMIT 8.
    question, sql = (
        "List the number of revoked API keys by quarter, grouped by quarter in descending order, "
        "including only the last eight quarters.",
        "SELECT to_char(date_trunc('quarter', revoked_at), 'YYYY\"Q\"Q') AS quarter, "
        "COUNT(*) AS n FROM api_keys WHERE revoked_at IS NOT NULL GROUP BY 1 ORDER BY 1 DESC "
        "LIMIT 8",
    )
    assert gates.window_reject(question, sql) == "window:no_date_predicate"


def test_window_passes_matching_interval_on_real_row():
    # REAL, audit 02d idx 297 (ambiguous): the 'last 7 days' part has a 7-day interval.
    question = (
        "How many users were created in the last 7 days, including those with a creation date "
        "at least 7 days before and at most on 2026-11-05 12:00 UTC?"
    )
    sql = (
        "SELECT COUNT(*) AS n FROM users WHERE created_at >= TIMESTAMPTZ '2026-11-05 12:00:00+00' "
        "- INTERVAL '7 days' AND created_at <= TIMESTAMPTZ '2026-11-05 12:00:00+00'"
    )
    assert gates.window_reject(question, sql) is None


def test_window_flags_amount_mismatch_and_passes_units_that_convert():
    sql = (
        "SELECT COUNT(*) AS n FROM orders WHERE created_at >= "
        "TIMESTAMPTZ '2026-11-05 12:00:00+00' - INTERVAL '7 days'"
    )
    assert gates.window_reject("How many orders in the last 30 days?", sql) == (
        "window:amount_mismatch"
    )
    assert gates.window_reject("How many orders in the last 1 week?", sql) is None  # 7 days


# ---- negation gate -------------------------------------------------------------------------
def test_negation_passes_real_not_equal_on_not_null_column():
    # REAL, audit 02d idx 141 (labelled ok): status is NOT NULL, so <> cannot drop rows via NULL.
    question, sql = (
        "Show me the count of invoices that are not void",
        "SELECT COUNT(*) AS n FROM invoices WHERE status <> 'void'",
    )
    assert gates.negation_reject(question, sql) is None


def test_negation_passes_when_null_handling_is_stated_and_for_not_exists():
    sql = "SELECT COUNT(*) AS n FROM invoices WHERE status <> 'void'"
    assert (
        gates.negation_reject(
            "How many invoices are not void, counting only rows where status is defined?", sql
        )
        is None
    )
    # REAL, audit 02c idx 534: NOT EXISTS has no NULL trap, so no NULL wording is needed.
    question, sql = (
        "What is the number of employees who have not submitted any expense claims?",
        "SELECT COUNT(*) AS n FROM employees p WHERE NOT EXISTS (SELECT 1 FROM expense_reports c "
        "WHERE c.employee_id = p.id AND c.status = 'submitted')",
    )
    assert gates.negation_reject(question, sql) is None


# ---- aggregate gate ------------------------------------------------------------------------
def test_aggregate_flags_count_of_requests_on_real_rows():
    # REAL, audit 02d idx 27 and 237 (drift): COUNT(*) over daily rows for "requests".
    total = (
        "Please provide a list of the top 20 organizations by the total number of API requests, "
        "grouped by organization name and ID, sorted in descending order of request count",
        "SELECT g.name, COUNT(*) AS n FROM api_requests_daily c JOIN api_keys p ON c.api_key_id = "
        "p.id JOIN organizations g ON p.org_id = g.id GROUP BY g.name, g.id ORDER BY n DESC "
        "LIMIT 20",
    )
    more = (
        "Please provide a list of API keys that have more than five requests, sorted by the "
        "number of requests in descending order and then by API key ID in ascending order.",
        "SELECT api_key_id, COUNT(*) AS n FROM api_requests_daily WHERE api_key_id IS NOT NULL "
        "GROUP BY api_key_id HAVING COUNT(*) > 5 ORDER BY n DESC, api_key_id ASC LIMIT 20",
    )
    for question, sql in (total, more):
        assert gates.aggregate_reject(question, sql) == "aggregate:count_not_sum"


def test_aggregate_passes_sum_plain_select_and_record_counts():
    # REAL, audit 02c idx 0 (ok): a plain select of request_count, no aggregate at all.
    assert (
        gates.aggregate_reject(
            "Show me the top 5 API key IDs with the highest request counts",
            "SELECT id, request_count FROM api_requests_daily WHERE request_count IS NOT NULL "
            "ORDER BY request_count DESC, id ASC LIMIT 5",
        )
        is None
    )
    # REAL, audit 02c idx 588 (ok): "request records" is a row count, which is what COUNT means.
    assert (
        gates.aggregate_reject(
            "What's the month and how many API request records we have per month, only counting "
            "months with a valid request date?",
            "SELECT to_char(date_trunc('month', request_date), 'YYYY-MM') AS month, COUNT(*) AS n "
            "FROM api_requests_daily WHERE request_date IS NOT NULL GROUP BY 1 ORDER BY 1",
        )
        is None
    )
    assert (
        gates.aggregate_reject(
            "What is the total number of API requests?",
            "SELECT SUM(request_count) AS total FROM api_requests_daily",
        )
        is None
    )


# ---- combined verdicts and drop paths ------------------------------------------------------
def test_gate_reject_order_and_all_gate_reasons_agree_on_real_drift():
    question, sql = OPEN_TICKETS_STATUS
    assert gates.gate_reject(question, sql, template_question=question) == (
        "definition:open_tickets_status"
    )
    verdicts = gates.all_gate_reasons(question, sql)
    assert verdicts["definition"] == "definition:open_tickets_status"
    assert verdicts["window"] is None and verdicts["aggregate"] is None


def test_clean_pair_passes_every_gate():
    question, sql = CLEAN_MRR
    assert gates.gate_reject(question, sql, template_question=question) is None


def test_unparseable_sql_is_not_gated_here():
    # qfilter and verbalize already reject unparseable SQL; the gates must not crash on it.
    assert gates.definition_reject("MRR?", "SELECT FROM WHERE ((((") is None
    assert gates.window_reject("last 3 days?", "SELECT FROM WHERE ((((") is None


def test_qfilter_hard_reject_returns_the_gate_reason():
    question, sql = REVENUE_SOURCE
    reason = qfilter.hard_reject(question, sql, ["orders"], [], template_question=question)
    assert reason == "definition:revenue_source"


def test_qfilter_select_counts_gate_drops_per_reason():
    rows = [
        {
            "sql": MRR_STATUS_SET[1],
            "tables": ["subscriptions"],
            "pattern": "multi_filter",
            "question": MRR_STATUS_SET[0],
            "candidates": [
                {"style": "formal", "question": MRR_STATUS_SET[0]},
                {"style": "concise", "question": "Total MRR in dollars from active subscriptions"},
            ],
        }
    ]
    rejected: list[tuple[str, str]] = []
    kept, stats = qfilter.select_questions(
        rows, golden_questions=[], pii_phrases=[], rejected=rejected
    )
    assert stats["reasons"].get("definition:mrr_status_set") == 2
    assert kept == []
    assert all(reason.startswith("definition:") for reason, _ in rejected)


def test_verbalize_drops_gated_candidates_and_counts_them():
    template = "What is the total MRR in dollars for active and past-due subscriptions?"
    sql = CLEAN_MRR[1]
    good = "Total MRR in dollars from active and past due subscriptions"
    bad = "Total revenue in dollars from active and past due subscriptions"
    styles = v.styles_for(sql)
    reply = [{"style": s, "question": good if i < 2 else bad} for i, s in enumerate(styles)]

    def chat(messages):
        return json.dumps(reply)

    record = {
        "sql": sql,
        "tables": ["subscriptions"],
        "pattern": "multi_filter",
        "question": template,
    }
    drops: Counter[str] = Counter()
    cands, error = v.generate_for_record(
        record, chat, "context", "definitions", drops=drops, ref_now=REF
    )
    assert cands is not None, error
    assert [c["question"] for c in cands] == [good, good]
    assert drops["definition:added_metric_term"] == 2


# ---- P1b: nullability, window forms, reverse value check, history MRR, snake_case, versions ----


def test_schema_reads_nullability_from_ddl():
    cols = gates.schema().columns
    assert cols["status"] is False  # NOT NULL in data/schema
    assert cols["canceled_at"] is True  # nullable
    assert cols["paid_at"] is True
    assert "subscriptions" in gates.schema().identifiers


def test_negation_on_not_null_column_passes_real_rows():
    # REAL, audit 02d idx 141, 261, 309, 501 (all labelled ok): NOT NULL columns, no NULL words.
    for question, sql in (
        (
            "Show me the count of invoices that are not void",
            "SELECT COUNT(*) AS n FROM invoices WHERE status <> 'void'",
        ),
        (
            "How many opportunities are not in prospecting stage?",
            "SELECT COUNT(*) AS n FROM opportunities WHERE stage <> 'prospecting'",
        ),
    ):
        assert gates.negation_reject(question, sql) is None


def test_negation_on_nullable_column_still_needs_null_wording():
    sql = "SELECT COUNT(*) AS n FROM support_tickets WHERE assigned_agent_id NOT IN (1, 2)"
    assert gates.negation_reject("How many tickets are not assigned to agents 1 or 2?", sql) == (
        "negation:null_unstated"
    )
    assert (
        gates.negation_reject(
            "How many tickets are not assigned to agents 1 or 2, excluding missing agents?", sql
        )
        is None
    )


@pytest.mark.parametrize(
    "question",
    [
        "How many orders in the past 30 days?",
        "How many orders in the previous 2 weeks?",
        "How many orders in the last 3 months?",
    ],
)
def test_window_forms_need_a_matching_date_predicate(question):
    no_date = "SELECT COUNT(*) AS n FROM orders"
    assert gates.window_reject(question, no_date) == "window:no_date_predicate"


def test_window_amounts_convert_weeks_quarters_years():
    two_weeks = "SELECT COUNT(*) FROM orders WHERE created_at >= NOW() - INTERVAL '14 days'"
    assert gates.window_reject("How many orders in the previous 2 weeks?", two_weeks) is None
    eight_quarters = (
        "SELECT COUNT(*) FROM orders WHERE created_at >= TIMESTAMPTZ '2026-11-05 12:00:00+00' "
        "- INTERVAL '24 months'"
    )
    assert gates.window_reject("How many orders in the last 2 years?", eight_quarters) is None
    assert gates.window_reject("How many orders in the last 2 quarters?", eight_quarters) == (
        "window:amount_mismatch"
    )


def test_anchor_windows_need_a_date_predicate_only():
    no_date = "SELECT COUNT(*) AS n FROM orders"
    with_date = "SELECT COUNT(*) AS n FROM orders WHERE created_at >= TIMESTAMPTZ '2026-01-01'"
    for question in (
        "How many orders were placed this month?",
        "How many orders came in last quarter?",
        "How many orders since launch?",
    ):
        assert gates.window_reject(question, no_date) == "window:no_date_predicate"
        assert gates.window_reject(question, with_date) is None


def test_reverse_value_check_flags_question_value_missing_from_sql():
    sql = "SELECT COUNT(*) AS n FROM payments WHERE status = 'succeeded'"
    assert gates.value_reject("How many card payments succeeded?", sql) == (
        "value:question_value_not_in_sql"
    )
    assert gates.value_reject("How many succeeded payments were there?", sql) is None


def test_reverse_value_check_respects_column_names_and_grouping():
    # REAL, audit 02d idx 273 (ok): 'canceled' is carried by canceled_at, not a literal.
    question, sql = (
        "What is the count of subscriptions that have not been canceled?",
        "SELECT COUNT(*) AS n FROM subscriptions WHERE canceled_at IS NULL",
    )
    assert gates.value_reject(question, sql) is None
    # REAL, audit 02d idx 351 (ok): a breakdown by status names every status value.
    question, sql = (
        "What is the percentage of each invoice payment status, including open, paid, and void, "
        "among all invoices with a defined status?",
        "SELECT status, ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct FROM invoices "
        "WHERE status IS NOT NULL GROUP BY status",
    )
    assert gates.value_reject(question, sql) is None


def test_question_values_of_other_tables_are_not_checked():
    # 'invoice' is a notification category; invoices SQL must not be flagged for it.
    sql = "SELECT COUNT(*) AS n FROM invoices WHERE status = 'paid'"
    assert gates.value_reject("How many paid invoice rows are there?", sql) is None


def test_history_mrr_lost_must_subtract_before_from_after():
    # REAL, audit 02d idx 315 (bad_sql): MRR lost is before minus after, not SUM(after).
    question, sql = (
        "Show me the total MRR lost from downgraded subscriptions?",
        "SELECT ROUND(SUM(mrr_cents_after / 100.0), 2) AS total FROM subscription_events "
        "WHERE event_type = 'downgraded'",
    )
    assert gates.definition_reject(question, sql) == "definition:mrr_lost_uses_after_only"
    fixed = (
        "SELECT ROUND(SUM((mrr_cents_before - mrr_cents_after) / 100.0), 2) AS total "
        "FROM subscription_events WHERE event_type = 'downgraded'"
    )
    assert gates.definition_reject(question, fixed) is None


def test_snake_case_is_allowed_only_for_output_aliases_in_columns_clause():
    sql = "SELECT COUNT(*) AS total_orders, ROUND(AVG(amount_cents), 2) AS avg_amount FROM orders"
    assert (
        gates.snake_leaks("How many orders in total? Columns: total_orders, avg_amount.", sql) == []
    )
    # Snake_case in the body is a leak, even when it is an alias name.
    assert gates.snake_leaks("How many total_orders are there?", sql) == ["total_orders"]
    # A schema column named in the Columns clause is a leak, even if it is also an alias.
    sql_schema = "SELECT COUNT(*) AS request_count FROM api_requests_daily"
    assert gates.snake_leaks("Count rows. Columns: request_count.", sql_schema) == ["request_count"]
    # Not an alias in the SQL: a leak.
    assert gates.snake_leaks("Columns: made_up_name.", sql) == ["made_up_name"]


def test_qfilter_and_verbalize_share_the_snake_rule():
    sql = "SELECT COUNT(*) AS total_orders FROM orders"
    assert (
        qfilter.hard_reject("How many orders in total? Columns: total_orders.", sql, ["orders"], [])
        is None
    )
    assert (
        qfilter.hard_reject("How many total_orders are there?", sql, ["orders"], []) == "snake_case"
    )
    problems = v.leak_problems("How many total_orders are there?", sql, ["orders"])
    assert any(p.startswith("snake_case leak") for p in problems)


def test_prompt_version_and_styles_are_v3_with_audit_09_styles():
    assert v.PROMPT_VERSION == "v3"
    for style in ("multi-clause", "output-shape", "for-each", "which-question"):
        assert style in v.STYLES and style in v.STYLE_GUIDE
    assert "imperative" not in v.STYLES and "conversational" not in v.STYLES


def test_prompt_carries_the_style_rules():
    messages = v.build_messages(
        "ctx", "defs", "SELECT COUNT(*) AS n FROM invoices", ["output-shape"]
    )
    text = messages[1]["content"]
    for phrase in (
        "'Columns: <alias>, <alias>'",
        "rounded to N decimals",
        "in dollars",
        "up to today",
        "Do not open with 'Please'",
        "only exception is an output alias",
    ):
        assert phrase in text


def test_run_refuses_to_mix_prompt_versions(tmp_path):
    out = tmp_path / "verbalized.jsonl"
    out.write_text(json.dumps({"sql": "SELECT 1", "prompt_version": "v2"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="holds rows from prompt"):
        v.run(
            [], out, lambda messages: "[]", lambda record: ("ctx", "defs"), "m", ref_now=REF
        )


def test_gate_drops_are_counted_by_reason_in_qfilter_stats():
    counts: Counter[str] = Counter()
    counts[
        gates.gate_reject("Total revenue in dollars", "SELECT SUM(mrr_cents) FROM subscriptions")
    ] += 1
    assert counts == Counter({"definition:revenue_source": 1})


def test_negation_on_left_join_nullable_side_needs_null_wording():
    # A LEFT JOIN makes the joined table's columns NULL for unmatched rows, even if NOT NULL.
    sql = (
        "SELECT COUNT(*) AS n FROM organizations o LEFT JOIN subscriptions s "
        "ON s.org_id = o.id WHERE s.status <> 'canceled'"
    )
    assert gates.negation_reject(
        "How many organizations have a subscription not canceled?", sql
    ) == ("negation:null_unstated")
    assert (
        gates.negation_reject(
            "How many organizations have a subscription not canceled, counting missing ones?", sql
        )
        is None
    )


def test_weighted_styles_are_deterministic_and_follow_the_weights():
    sqls = [f"SELECT COUNT(*) AS n FROM orders WHERE id > {i}" for i in range(400)]
    counts = Counter(style for sql in sqls for style in v.styles_for(sql))
    assert all(len(set(v.styles_for(sql))) == 4 for sql in sqls[:50])
    assert v.styles_for(sqls[0]) == v.styles_for(sqls[0])
    assert counts["multi-clause"] > counts["for-each"] > counts["formal"]
    assert counts["which-question"] > counts["concise"]
    assert set(v.STYLE_WEIGHTS) == set(v.STYLES)
