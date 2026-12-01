"""Column-alias lists rename columns by position, so the name-based PII checks cannot see them.

The Guard refuses a list on a base table outright, and a list on a derived table, CTE or table
function when its body reads personal data. No database needed.
"""

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.guard import GuardViolation, guard_sql

DICTIONARY = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")


def rule_of(sql: str) -> str:
    with pytest.raises(GuardViolation) as info:
        guard_sql(
            sql,
            dialect=get_dialect("postgres"),
            allowed_tables=set(DICTIONARY.tables),
            blocked_columns=DICTIONARY.blocked_columns(),
        )
    return info.value.rule


def guard(sql: str):
    return guard_sql(
        sql,
        dialect=get_dialect("postgres"),
        allowed_tables=set(DICTIONARY.tables),
        blocked_columns=DICTIONARY.blocked_columns(),
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT u.c FROM users AS u(a, b, c)",
        "SELECT u.d FROM users u(a, b, c, d)",
        "SELECT l.d FROM leads l(a, b, c, d)",
        "SELECT e.c FROM employees e(a, b, c)",
        "SELECT u.id FROM users u(a, b, c) WHERE u.c LIKE 'a%'",
        "SELECT u.id FROM users u(a, b, c) ORDER BY u.c",
        "SELECT 1 AS x FROM plans p JOIN users u(a, b, c) USING (c)",
        # a list on a base table is refused even when the table holds no personal data
        "SELECT o.a FROM organizations o(a, b)",
        "SELECT x.id FROM users x(id)",
    ],
)
def test_column_alias_list_on_a_base_table_is_refused(sql):
    assert rule_of(sql) == "column_alias_list"


@pytest.mark.parametrize(
    "sql",
    [
        "WITH x(a, b, c) AS (SELECT id, role, email FROM users) SELECT x.c FROM x",
        "SELECT q.c FROM (SELECT id, role, email FROM users) q(a, b, c)",
        "WITH a AS (SELECT email FROM users), b(x) AS (SELECT email FROM a) SELECT x FROM b",
        "SELECT q.n FROM (SELECT count(*) FROM users) q(n)",
        "SELECT q.n FROM (SELECT id FROM users) q(n) JOIN plans p ON p.id = q.n",
    ],
)
def test_column_alias_list_over_personal_data_is_refused(sql):
    assert rule_of(sql) == "column_alias_list"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT q.x FROM (SELECT id, name FROM organizations) q(x, y)",
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 5) "
        "SELECT n FROM r",
        "SELECT g.n FROM generate_series(1, 3) AS g(n)",
        "SELECT o.id FROM organizations o WHERE o.id IN (SELECT id FROM plans)",
    ],
)
def test_column_alias_lists_over_safe_bodies_stay_allowed(sql):
    guard(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT schema_to_xml('public', true, false, '')",
        "SELECT json_populate_recordset(NULL::users, '[]')",
    ],
)
def test_xml_and_record_dump_functions_are_not_on_the_allowlist(sql):
    assert rule_of(sql) == "function_not_allowed"
