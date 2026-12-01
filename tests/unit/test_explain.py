"""Unit tests for the SQL explainer: golden SQL plus hand-checked phrases (no DB, no model)."""

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.core.profile import load_profile
from t2sql.explain import GENERIC_LINE, explain_sql
from t2sql.explain import explain as explain_module
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.golden import load_all_golden
from t2sql.validation.splits import split_of

DIALECT = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml").dialect
GOLDEN = load_all_golden(REPO_ROOT / "data" / "eval" / "golden")
DICTIONARY = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")
_DEV = [item for item in sorted(GOLDEN, key=lambda i: i.id) if split_of(item.template) == "dev"]
# Spread 20 dev items across the whole dev set (deterministic: no randomness, same items every run).
DEV_SAMPLE = _DEV[:: max(1, len(_DEV) // 20)][:20]

_PLACEHOLDER = "could not be described"


def _joined(lines: list[str]) -> str:
    return "\n".join(lines)


def test_dev_sample_is_twenty_dev_items():
    assert len(DEV_SAMPLE) == 20
    assert all(split_of(item.template) == "dev" for item in DEV_SAMPLE)


@pytest.mark.parametrize("item", DEV_SAMPLE, ids=lambda i: i.id)
def test_gold_dev_sql_explained_without_fallback(item):
    lines = explain_sql(item.sql, DIALECT)
    assert lines, "explanation must not be empty"
    assert all(isinstance(line, str) and line.strip() for line in lines)
    assert GENERIC_LINE not in lines
    assert not any(_PLACEHOLDER in line for line in lines), lines


def test_every_gold_item_explained_without_fallback():
    # Stronger than the sample: the whole golden set must stay describable.
    fallbacks = [
        item.id
        for item in GOLDEN
        if any(_PLACEHOLDER in line for line in explain_sql(item.sql, DIALECT))
    ]
    assert fallbacks == []


def test_mrr_filter_and_aggregate_in_words():
    lines = explain_sql(
        "SELECT SUM(mrr_cents) / 100.0 AS mrr_dollars FROM subscriptions "
        "WHERE status IN ('active', 'past_due')",
        DIALECT,
    )
    text = _joined(lines)
    assert "Reads from subscriptions." in lines
    assert "Keeps only rows where status is 'active' or 'past_due'." in lines
    assert "the sum of mrr_cents divided by 100.0 (named mrr_dollars)" in text


def test_churn_count_distinct_and_time_window():
    lines = explain_sql(
        "SELECT COUNT(DISTINCT org_id) AS churned_customers FROM subscriptions "
        "WHERE status = 'canceled' AND canceled_at > TIMESTAMPTZ '2026-11-05 12:00:00+00' "
        "- interval '30 days'",
        DIALECT,
    )
    text = _joined(lines)
    assert "Keeps only rows where status is 'canceled'." in lines
    assert "canceled_at is after '2026-11-05 12:00:00+00' minus 30 days" in text
    assert "the number of distinct org_id (named churned_customers)" in text


def test_join_group_order_and_limit():
    lines = explain_sql(
        "SELECT c.code, COUNT(r.id) AS redemptions FROM coupons AS c "
        "JOIN coupon_redemptions AS r ON r.coupon_id = c.id "
        "GROUP BY c.code ORDER BY redemptions DESC, c.code LIMIT 3",
        DIALECT,
    )
    text = _joined(lines)
    assert "Reads from coupons (alias c)." in lines
    assert "Joins coupon_redemptions (alias r) on r.coupon_id equals c.id." in lines
    assert "Groups the results by c.code." in lines
    assert "Sorted by redemptions (descending), then by c.code (ascending)." in lines
    assert "Returns at most 3 rows." in lines
    assert "Joins" in text


def test_left_join_and_comma_join_are_called_out():
    left = explain_sql("SELECT a.x FROM a LEFT JOIN b ON b.id = a.id", DIALECT)
    assert "Left-joins b on b.id equals a.id." in left
    comma = explain_sql("SELECT * FROM a, b", DIALECT)
    assert any("no join condition" in line for line in comma)


def test_cte_steps_and_nested_filter_summarised():
    lines = explain_sql(
        "WITH x AS (SELECT org_id FROM subscriptions WHERE status <> 'trialing') "
        "SELECT COUNT(*) FROM x WHERE org_id NOT IN (SELECT id FROM organizations)",
        DIALECT,
    )
    text = _joined(lines)
    assert "Step 'x': Reads from subscriptions." in lines
    assert "Reads from the result of step 'x'." in lines
    assert "Keeps only rows where org_id is not among the results of a nested query." in lines
    assert "organizations" in text


def test_union_is_named():
    lines = explain_sql("SELECT 1 UNION ALL SELECT 2", DIALECT)
    assert lines[0] == "Combines two queries with UNION ALL (keeps duplicates)."


def test_case_and_rounding_read_naturally():
    lines = explain_sql(
        "SELECT ROUND(100.0 * SUM(CASE WHEN plan_tier = 'enterprise' THEN mrr_cents ELSE 0 END) "
        "/ SUM(mrr_cents), 2) AS pct FROM subscriptions",
        DIALECT,
    )
    text = _joined(lines)
    assert "rounded to 2 places" in text
    assert "when plan_tier is 'enterprise'" in text


def test_non_select_statement_gets_a_plain_line():
    lines = explain_sql("DELETE FROM users", DIALECT)
    assert len(lines) == 1
    assert "delete" in lines[0]


@pytest.mark.parametrize("sql", ["", "SELEC nonsense ((", None, 42])
def test_odd_input_never_raises(sql):
    assert explain_sql(sql, DIALECT) == [GENERIC_LINE]


def test_unknown_dialect_name_falls_back_to_default_parsing():
    lines = explain_sql("SELECT 1", "no_such_dialect")
    assert lines and GENERIC_LINE not in lines


def test_unexpected_internal_error_returns_generic_line(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("simulated bug")

    monkeypatch.setattr(explain_module, "_explain", boom)
    assert explain_sql("SELECT 1", DIALECT) == [GENERIC_LINE]


def test_one_bad_clause_does_not_hide_the_rest(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("simulated bug")

    monkeypatch.setattr(explain_module, "_where_lines", broken)
    lines = explain_sql("SELECT plan_tier FROM subscriptions WHERE status = 'active'", DIALECT)
    assert "Reads from subscriptions." in lines
    assert "Returns plan_tier." in lines
    assert any(_PLACEHOLDER in line for line in lines)


def test_dictionary_adds_meaning_to_literal_values():
    sql = "SELECT COUNT(*) FROM subscriptions WHERE status IN ('active', 'past_due')"
    plain = _joined(explain_sql(sql, DIALECT))
    enriched = _joined(explain_sql(sql, DIALECT, DICTIONARY))
    assert "status is 'active' or 'past_due'" in plain
    assert "status is 'active' (" in enriched
    assert "'past_due' (" in enriched
