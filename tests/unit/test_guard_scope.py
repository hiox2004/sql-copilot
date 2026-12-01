"""Guard scope rules (2026-12-01 review L1): sibling aliases and bare `*` are judged by scope.

No database needed. Allowed cases must pass; every blocked case must still be refused, including
the CTE-shadowing and JOIN ... USING cases recorded in entry 046.
"""

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.guard import GuardViolation, guard_sql

DICTIONARY = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")


def guard(sql: str):
    return guard_sql(
        sql,
        dialect=get_dialect("postgres"),
        allowed_tables=set(DICTIONARY.tables),
        blocked_columns=DICTIONARY.blocked_columns(),
    )


def rule_of(sql: str) -> str:
    with pytest.raises(GuardViolation) as info:
        guard(sql)
    return info.value.rule


# ---- L1a: the same alias in separate, non-nested scopes is allowed ----


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT (SELECT count(*) FROM orders o) AS a, (SELECT count(*) FROM order_items o) AS b",
        "SELECT (SELECT count(*) FROM orders o) a, (SELECT count(*) FROM users o) b",
        "SELECT (SELECT count(*) FROM orders o), (SELECT count(*) FROM organizations o)",
        # a CTE body and the main query are separate scopes
        "WITH c AS (SELECT o.id FROM orders o) SELECT o.id FROM users o",
        # two sibling derived tables reuse an alias
        "SELECT p.n, q.n FROM (SELECT count(*) n FROM orders o) p, "
        "(SELECT count(*) n FROM organizations o) q",
    ],
)
def test_sibling_scopes_may_reuse_an_alias(sql):
    assert guard(sql).sql


# ---- L1a: real ambiguity is still refused ----


@pytest.mark.parametrize(
    ("sql", "rule"),
    [
        # same scope: two tables under one alias
        ("SELECT u.id FROM users u JOIN orders u ON u.id = 1", "ambiguous_alias"),
        # nested: the inner alias would shadow the outer one
        (
            "SELECT a.id FROM organizations a WHERE EXISTS(SELECT 1 FROM users a WHERE a.id = 1)",
            "ambiguous_alias",
        ),
        (
            "SELECT o.id FROM orders o WHERE EXISTS (SELECT 1 FROM organizations o WHERE o.id = 1)",
            "ambiguous_alias",
        ),
        # a derived table in FROM is nested in the outer scope
        ("SELECT x.id FROM organizations x, (SELECT 1 AS id FROM plans x) q", "ambiguous_alias"),
    ],
)
def test_real_alias_ambiguity_is_refused(sql, rule):
    assert rule_of(sql) == rule


# ---- L1a: a PII column reached through a reused sibling alias is still refused ----


@pytest.mark.parametrize(
    "sql",
    [
        # o names users in one sibling and orders in the other: the flat check must still see it
        "SELECT (SELECT count(*) FROM orders o) a, (SELECT o.email FROM users o LIMIT 1) b",
        "SELECT (SELECT count(*) FROM orders o) a, (SELECT o.* FROM users o LIMIT 1) b",
        "SELECT (SELECT count(*) FROM orders o) a, (SELECT to_json(o) FROM users o) b",
    ],
)
def test_pii_through_a_reused_sibling_alias_is_refused(sql):
    assert rule_of(sql) in {"pii_column", "pii_star", "pii_whole_row", "function_not_allowed"}


# ---- L1b: a bare * is allowed when its own FROM reads no PII table ----


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM plans WHERE id IN (SELECT id FROM users)",
        "SELECT * FROM plans p WHERE EXISTS (SELECT 1 FROM users u WHERE u.id = p.id)",
        "SELECT * FROM plans UNION ALL SELECT * FROM plans",
        "SELECT * FROM plans WHERE id IN (SELECT id FROM users u JOIN plans p ON p.id = u.id)",
        # a star over a WITH name whose body reads only safe tables
        "WITH c AS (SELECT id FROM plans) SELECT * FROM c",
        # a CTE that shadows users with a safe body: the real users table is not read
        "WITH users AS (SELECT id FROM plans) SELECT * FROM users",
        # alias.* over a safe alias, even with a PII table elsewhere in the query
        "SELECT o.* FROM organizations o JOIN users u ON u.org_id = o.id",
    ],
)
def test_star_without_a_pii_table_in_its_from_is_allowed(sql):
    assert guard(sql).sql


# ---- L1b: * over a PII table is still refused, in every shape ----


@pytest.mark.parametrize(
    ("sql", "rule"),
    [
        ("SELECT * FROM users", "pii_star"),
        ("SELECT u.* FROM users u", "pii_star"),
        ("SELECT * FROM organizations o JOIN users u ON u.org_id = o.id", "pii_star"),
        # derived tables read the PII table in their FROM
        ("SELECT * FROM (SELECT * FROM users) q", "pii_star"),
        ("SELECT * FROM (SELECT id FROM users) q", "pii_star"),
        # CTEs, including one that shadows a real PII table
        ("WITH c AS (SELECT * FROM users) SELECT * FROM c", "pii_star"),
        ("WITH x AS (SELECT email FROM users) SELECT * FROM x", "pii_star"),
        ("WITH users AS (SELECT email FROM users) SELECT * FROM users", "pii_star"),
        # unions: each side is its own star
        ("SELECT * FROM plans UNION SELECT * FROM users", "pii_star"),
        ("SELECT id FROM users UNION SELECT * FROM users", "pii_star"),
    ],
)
def test_star_over_a_pii_table_is_refused(sql, rule):
    assert rule_of(sql) == rule


# ---- entry 046 cases, re-checked against the new scope rules ----


@pytest.mark.parametrize(
    ("sql", "rule"),
    [
        ("WITH users AS (SELECT email FROM users) SELECT id FROM users", "pii_column"),
        ("WITH users AS (SELECT email FROM users) SELECT count(*) FROM users", "pii_column"),
        ("SELECT count(*) FROM users u JOIN employees e USING (email)", "pii_column"),
        ("SELECT count(*) FROM users u JOIN plans p USING (email)", "pii_column"),
    ],
)
def test_entry_046_shadowing_and_using_cases_stay_refused(sql, rule):
    assert rule_of(sql) == rule


def test_entry_046_safe_using_join_is_still_allowed():
    assert guard("SELECT count(*) FROM users u JOIN organizations o USING (id)").sql
