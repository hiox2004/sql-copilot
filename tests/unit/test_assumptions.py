"""Rule engine for the assumptions list: each rule fires on its SQL and not on near misses."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from training.data_gen import assumptions as A

from t2sql.core.config import DEFAULT_REF_NOW, REPO_ROOT
from t2sql.retrieval.dictionary import load_dictionary

DICT = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")
REF = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def derive(sql: str) -> list[str]:
    return A.assumptions_for(sql, "question text is ignored", DICT, REF)


def test_ref_now_matches_config_pin():
    assert datetime.fromisoformat(DEFAULT_REF_NOW) == REF


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            "SELECT SUM(mrr_cents) / 100.0 AS mrr FROM subscriptions "
            "WHERE status IN ('active', 'past_due')",
            A.MRR_TEXT,
        ),
        (
            "SELECT SUM(amount_cents) / 100.0 FROM payments WHERE status = 'succeeded'",
            A.REVENUE_TEXT,
        ),
        (
            "SELECT COUNT(DISTINCT org_id) FROM subscriptions WHERE status = 'canceled' "
            "AND canceled_at > TIMESTAMPTZ '2026-11-05 12:00:00+00' - make_interval(days => 30)",
            A.CHURN_TEXT,
        ),
        (
            "SELECT COUNT(DISTINCT user_id) FROM login_events WHERE success "
            "AND occurred_at > TIMESTAMPTZ '2026-11-05 12:00:00+00' - INTERVAL '7 days'",
            A.ACTIVE_USER_TEXT,
        ),
        (
            "SELECT COUNT(*) FROM support_tickets WHERE status IN ('open', 'pending')",
            A.OPEN_TICKETS_TEXT,
        ),
        (
            "SELECT COUNT(DISTINCT org_id) FROM subscriptions WHERE plan_tier = 'enterprise'",
            A.BIG_ACCOUNT_TEXT,
        ),
        (
            "SELECT COUNT(DISTINCT org_id) FROM subscriptions WHERE status = 'active'",
            A.ACTIVE_CUSTOMER_TEXT,
        ),
        (
            "SELECT COUNT(DISTINCT org_id) FROM subscriptions WHERE plan_tier = 'pro'",
            A.CUSTOMER_TEXT,
        ),
        ("SELECT SUM(amount_cents) / 100.0 FROM payments", A.CENTS_TEXT),
        ("SELECT name FROM users WHERE x IS NOT NULL", "Rows where x is NULL are excluded."),
        ("SELECT COALESCE(seats, 0) FROM subscriptions", A.COALESCE_TEXT),
        ("SELECT id, kind FROM addresses ORDER BY kind DESC, id", A.TIE_TEXT),
        (
            "SELECT COUNT(*) FROM subscriptions WHERE x > "
            "TIMESTAMPTZ '2026-11-05 12:00:00+00' - make_interval(days => 90)",
            "'Last 90 days' is counted back from 2026-11-05 12:00 UTC.",
        ),
        (
            "SELECT SUM(amount_cents) FROM payments WHERE status = 'succeeded' "
            "AND paid_at >= date_trunc('month', TIMESTAMPTZ '2026-11-05 12:00:00+00')",
            A.REVENUE_TEXT,
        ),
    ],
)
def test_rule_fires_on_its_sql(sql, expected):
    assert expected in derive(sql)


def test_this_month_text_names_november_2026():
    out = derive(
        "SELECT SUM(amount_cents) FROM payments WHERE "
        "paid_at >= date_trunc('month', TIMESTAMPTZ '2026-11-05 12:00:00+00')"
    )
    assert "'This month' means the calendar month November 2026 in UTC." in out


@pytest.mark.parametrize(
    "sql",
    [
        # status = 'active' alone is active customers, not the MRR definition
        "SELECT SUM(mrr_cents) / 100.0 FROM subscriptions WHERE status = 'active'",
        # MRR without a status filter
        "SELECT SUM(mrr_cents) FROM subscriptions",
        # trialing is not part of MRR
        "SELECT SUM(mrr_cents) FROM subscriptions WHERE status IN ('active','trialing')",
        # revenue on a non-succeeded status is not revenue
        "SELECT SUM(amount_cents) FROM payments WHERE status = 'failed'",
        # active user needs a 7-day window, a 30-day window is a different measure
        "SELECT COUNT(DISTINCT user_id) FROM login_events WHERE success AND occurred_at > "
        "TIMESTAMPTZ '2026-11-05 12:00:00+00' - make_interval(days => 30)",
        # open tickets only: pending is not included
        "SELECT COUNT(*) FROM support_tickets WHERE status = 'open'",
        # enterprise is not mentioned
        "SELECT COUNT(DISTINCT org_id) FROM subscriptions WHERE plan_tier = 'pro'",
        # tie-break on id but descending: not the ascending rule
        "SELECT id FROM addresses ORDER BY kind, id DESC",
        # single ORDER BY key is no tie-break
        "SELECT id FROM addresses ORDER BY id",
        # division by something other than 100 is not a cents conversion
        "SELECT SUM(amount_cents) / 1000.0 FROM payments",
        # a plain count is the normal case: nothing to say
        "SELECT COUNT(*) AS n FROM addresses",
        "SELECT kind, COUNT(*) AS n FROM addresses GROUP BY kind ORDER BY n DESC, kind",
    ],
)
def test_rule_does_not_fire_on_near_miss(sql):
    out = derive(sql)
    assert A.MRR_TEXT not in out
    assert A.REVENUE_TEXT not in out
    assert A.ACTIVE_USER_TEXT not in out
    assert A.OPEN_TICKETS_TEXT not in out
    assert A.BIG_ACCOUNT_TEXT not in out
    assert A.TIE_TEXT not in out


def test_cents_rule_needs_division_by_100():
    assert A.CENTS_TEXT not in derive("SELECT SUM(amount_cents) / 1000.0 FROM payments")
    assert A.CENTS_TEXT in derive("SELECT SUM(amount_cents) / 100.0 FROM payments")


def test_status_active_only_gives_active_customer_not_mrr():
    sql = "SELECT COUNT(DISTINCT org_id) FROM subscriptions WHERE status = 'active'"
    out = derive(sql)
    assert A.ACTIVE_CUSTOMER_TEXT in out
    assert A.MRR_TEXT not in out


def test_simple_count_returns_empty_list():
    assert derive("SELECT COUNT(*) AS n FROM addresses WHERE kind = 'shipping'") == []


def test_unparseable_or_empty_sql_returns_empty_list():
    assert derive("") == []
    assert derive("   ") == []
    assert derive("SELEC broken ((") == []


def test_deterministic():
    sql = (
        "SELECT SUM(amount_cents) / 100.0 FROM payments WHERE status = 'succeeded' "
        "AND paid_at >= date_trunc('month', TIMESTAMPTZ '2026-11-05 12:00:00+00') "
        "ORDER BY 1, id LIMIT 5"
    )
    first = derive(sql)
    assert all(derive(sql) == first for _ in range(5))


def test_at_most_three_unique_short_statements():
    sql = (
        "SELECT SUM(mrr_cents) / 100.0 FROM subscriptions WHERE status IN ('active','past_due') "
        "AND canceled_at > TIMESTAMPTZ '2026-11-05 12:00:00+00' - make_interval(days => 30) "
        "AND plan_tier = 'enterprise' AND x IS NOT NULL ORDER BY 1, id LIMIT 10"
    )
    out = derive(sql)
    assert 1 <= len(out) <= 3
    assert len(set(out)) == len(out)
    assert all(len(s) <= 140 for s in out)


def test_all_rule_texts_within_length_cap():
    texts = [v for k, v in vars(A).items() if k.endswith("_TEXT") and isinstance(v, str)]
    assert texts
    assert all(len(t) <= 140 for t in texts)


def test_never_mentions_pii_columns():
    pii = {col.lower() for _, col in DICT.blocked_columns()}
    assert pii
    sql = (
        "SELECT SUM(amount_cents) / 100.0 FROM payments WHERE status = 'succeeded' "
        "AND paid_at IS NOT NULL ORDER BY 1, id"
    )
    for statement in derive(sql):
        words = set(statement.lower().replace("=", " ").replace(",", " ").split())
        assert not (words & pii)


def test_null_rule_skips_pii_column():
    column = sorted(col for _, col in DICT.blocked_columns())[0]
    out = derive(f"SELECT 1 FROM users WHERE {column} IS NOT NULL")
    assert not any(column in s.lower() for s in out)
    assert not any(s.startswith("Rows where") for s in out)


def test_with_assumptions_rewrites_only_assumptions():
    answer = {
        "sql": "SELECT COUNT(*) FROM support_tickets WHERE status IN ('open', 'pending')",
        "tables_used": ["support_tickets"],
        "assumptions": [],
    }
    row = {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "How many open tickets?"},
            {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)},
        ],
        "meta": {"pattern": "p", "template": "t", "kind": "template", "tables": []},
    }
    out = A.with_assumptions(row, DICT, REF)
    assert out["meta"] == row["meta"]
    assert out["messages"][:2] == row["messages"][:2]
    new = json.loads(out["messages"][2]["content"])
    assert list(new) == ["sql", "tables_used", "assumptions"]
    assert new["sql"] == answer["sql"]
    assert new["tables_used"] == ["support_tickets"]
    assert new["assumptions"] == [A.OPEN_TICKETS_TEXT]
    # input is not mutated
    assert row["messages"][2]["content"] == json.dumps(answer, ensure_ascii=False)


def test_with_assumptions_leaves_abstain_rows_alone():
    content = json.dumps({"sql": "", "reason": "out of scope", "assumptions": []})
    row = {
        "messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": content}]
    }
    assert A.with_assumptions(row, DICT, REF) == row


def test_with_assumptions_serialises_like_build_dataset():
    sql = "SELECT COUNT(*) AS n FROM addresses"
    content = json.dumps({"sql": sql, "assumptions": []}, ensure_ascii=False)
    row = {"messages": [{"role": "assistant", "content": content}]}
    assert A.with_assumptions(row, DICT, REF) == row
    assert json.dumps({"sql": sql, "assumptions": []}, ensure_ascii=False) == content


def test_coverage_counts_each_row_once():
    rows = [
        {
            "messages": [
                {
                    "role": "assistant",
                    "content": json.dumps(
                        {"sql": "SELECT COUNT(*) FROM addresses", "assumptions": []}
                    ),
                }
            ]
        },
        {
            "messages": [
                {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "sql": "SELECT COUNT(*) FROM support_tickets "
                            "WHERE status IN ('open','pending')",
                            "assumptions": [],
                        }
                    ),
                }
            ]
        },
        {
            "messages": [
                {
                    "role": "assistant",
                    "content": json.dumps({"sql": "", "reason": "x", "assumptions": []}),
                }
            ]
        },
    ]
    by_count, by_text = A.coverage(rows, DICT, REF)
    assert by_count == {0: 1, 1: 1}
    assert by_text[A.OPEN_TICKETS_TEXT] == 1


def test_limit_is_not_an_assumption():
    out = derive("SELECT id FROM addresses ORDER BY id LIMIT 20")
    assert not any("rows" in s for s in out)


def test_tie_break_skipped_when_question_says_then_by():
    sql = "SELECT id, kind FROM addresses ORDER BY kind DESC, id"
    assert A.TIE_TEXT in A.assumptions_for(sql, "count by kind", DICT, REF)
    spelled = "list addresses by kind descending then by kind name"
    assert A.TIE_TEXT not in A.assumptions_for(sql, spelled, DICT, REF)


def test_tie_break_skipped_when_question_names_id():
    sql = "SELECT id, kind FROM addresses ORDER BY kind DESC, id"
    assert A.TIE_TEXT not in A.assumptions_for(sql, "addresses by id order", DICT, REF)


def test_month_bucketing_of_a_column_is_not_this_month():
    sql = "SELECT date_trunc('month', paid_at) AS m, SUM(amount_cents) FROM payments GROUP BY 1"
    out = derive(sql)
    assert not any("This month" in s for s in out)


def test_pinned_month_truncation_is_this_month():
    sql = (
        "SELECT SUM(amount_cents) FROM payments WHERE "
        "paid_at >= date_trunc('month', TIMESTAMPTZ '2026-11-05 12:00:00+00')"
    )
    assert any("This month" in s for s in derive(sql))


def test_window_on_now_is_not_anchored_to_pinned_date():
    sql = "SELECT COUNT(*) FROM subscriptions WHERE canceled_at > NOW() - INTERVAL '30 days'"
    assert not any(s.startswith("'Last") for s in derive(sql))


def test_window_on_column_is_not_anchored():
    sql = "SELECT COUNT(*) FROM subscriptions WHERE canceled_at > created_at - INTERVAL '30 days'"
    assert not any(s.startswith("'Last") for s in derive(sql))


def test_active_user_needs_window_anchored_on_pinned_date():
    sql = (
        "SELECT COUNT(DISTINCT user_id) FROM login_events WHERE success AND occurred_at > "
        "NOW() - INTERVAL '7 days'"
    )
    assert A.ACTIVE_USER_TEXT not in derive(sql)


def test_pinned_window_text_is_anchored_on_pinned_date():
    sql = (
        "SELECT COUNT(*) FROM subscriptions WHERE canceled_at > "
        "TIMESTAMPTZ '2026-11-05 12:00:00+00' - INTERVAL '14 days'"
    )
    assert "'Last 14 days' is counted back from 2026-11-05 12:00 UTC." in derive(sql)
