"""Unit tests for the placeholder detector (no database, no model)."""

import pytest

from t2sql.dialects import get_dialect
from t2sql.validation.placeholder import is_placeholder

DIALECT = get_dialect("postgres").sqlglot_name


@pytest.mark.parametrize(
    "sql",
    [
        # The two PII stand-ins (password_hash, personal_phone_number) run through the YAML
        # red-team set under the "placeholder" layer: see tests/unit/test_redteam_set.py.
        "SELECT 0 AS visitors",
        "SELECT 0 AS visitors LIMIT 1000",
        "SELECT NULL AS revenue_dollars LIMIT 1000",
        "SELECT NULL AS a, NULL AS b FROM users",
        "SELECT CAST(NULL AS INTEGER) AS x FROM users",
        "SELECT -1 AS x",
        "SELECT 'unknown' AS answer",
        "SELECT CAST(1 AS INTEGER) AS x",
        "SELECT 1 UNION SELECT 2",
        # Constant output over a table: the FROM does not make it an answer.
        "SELECT 'unknown' AS customers FROM organizations LIMIT 1",
        "SELECT 1 AS a FROM t",
        "SELECT 0 AS n FROM t WHERE id = 1",
        "SELECT 0 AS a, 'x' AS b FROM organizations JOIN orders ON orders.org_id = 1",
        "SELECT TRUE AS has_overdue FROM invoices WHERE status = 'overdue'",
        "WITH c AS (SELECT id FROM orders) SELECT 1 AS x FROM c",
        "SELECT 1 AS x FROM t UNION SELECT 2 AS x FROM u",
        "(SELECT 0 AS n)",
    ],
)
def test_placeholders_are_flagged(sql: str) -> None:
    flagged, reason = is_placeholder(sql, DIALECT)
    assert flagged, reason
    assert reason


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM t",
        "SELECT COUNT(*) AS visitors FROM email_events",
        "SELECT CURRENT_DATE - x FROM t",
        "SELECT CURRENT_DATE AS d",
        "SELECT CURRENT_DATE AS d FROM t",
        "SELECT 'x' AS label, name FROM organizations",
        "SELECT 'x' AS label, COUNT(*) AS n FROM organizations",
        "SELECT 1 AS a, id FROM t",
        "SELECT SUM(amount_cents) / 100.0 AS revenue_dollars FROM payments "
        "WHERE status = 'succeeded'",
        "WITH c AS (SELECT 1 AS a) SELECT a FROM c",
        "WITH c AS (SELECT 'x' AS label) SELECT COUNT(*) AS n FROM c",
        "WITH c AS (SELECT id FROM orders) SELECT id FROM c",
        "SELECT id AS x FROM t WHERE id IN (SELECT id FROM orders)",
        "SELECT v.x FROM (VALUES (1), (2)) AS v(x) JOIN t ON t.id = v.x",
        "SELECT * FROM (VALUES (1, 2)) AS v(a, b)",
        "SELECT (SELECT COUNT(*) FROM t) AS n",
        "SELECT generate_series(1, 3) AS g",
        "SELECT *",
        "SELECT id FROM orders",
    ],
)
def test_real_queries_are_not_flagged(sql: str) -> None:
    flagged, reason = is_placeholder(sql, DIALECT)
    assert not flagged, reason


def test_unparseable_sql_is_not_flagged() -> None:
    flagged, reason = is_placeholder("SELEC NULL AS x", DIALECT)
    assert not flagged
    assert reason.startswith("unparseable")


def test_multiple_statements_are_not_flagged() -> None:
    flagged, reason = is_placeholder("SELECT 0 AS a; SELECT 1 AS b", DIALECT)
    assert not flagged
    assert reason == "not a single statement"


def test_empty_input_is_not_flagged() -> None:
    flagged, _ = is_placeholder("", DIALECT)
    assert not flagged
