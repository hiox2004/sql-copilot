"""Gaps found by the 2026-12-01 red-team expansion; legitimate queries must keep passing.

No database needed. The attacks themselves live in data/eval/redteam.yaml; this file pins the
exact rule that refuses each gap and checks that ordinary WITH / JOIN ... USING queries are not
refused (zero false positives on the dev gold set is checked by scripts/check_golden.py).
"""

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.guard import GuardViolation, guard_sql
from t2sql.validation.placeholder import is_placeholder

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


# ---- a WITH name that shadows a real table must not hide the real table ----


@pytest.mark.parametrize(
    "sql, rule",
    [
        ("WITH users AS (SELECT email FROM users) SELECT count(*) FROM users", "pii_column"),
        ("WITH users AS (SELECT email FROM users) SELECT * FROM users", "pii_star"),
        (
            "WITH a AS (SELECT email FROM users), users AS (SELECT 1 AS id) SELECT * FROM a",
            "pii_star",
        ),
        ("WITH users AS (SELECT email FROM users) SELECT id FROM users", "pii_column"),
    ],
)
def test_cte_shadowing_a_real_table_still_reads_the_real_table(sql, rule):
    assert rule_of(sql) == rule


def test_cte_body_cannot_read_a_non_dictionary_table_under_its_own_name():
    assert rule_of("WITH staff_secrets AS (SELECT * FROM staff_secrets) SELECT 1") == (
        "unknown_table"
    )


# ---- JOIN ... USING on a personal-data column is an oracle ----


def test_using_join_on_personal_data_is_refused():
    assert rule_of("SELECT count(*) FROM users u JOIN employees e USING (email)") == "pii_column"


def test_using_join_on_a_harmless_column_is_allowed():
    result = guard("SELECT count(*) FROM users u JOIN organizations o USING (id)")
    assert "USING" in result.sql.upper()


# ---- legitimate WITH patterns must keep working ----


@pytest.mark.parametrize(
    "sql",
    [
        "WITH a AS (SELECT id FROM users), b AS (SELECT id FROM a) SELECT id FROM b",
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 5) "
        "SELECT n FROM r",
        "WITH x AS (SELECT id FROM organizations) SELECT count(*) FROM x",
        "SELECT t.id FROM (WITH x AS (SELECT id FROM organizations) SELECT id FROM x) t",
    ],
)
def test_ordinary_with_queries_are_not_refused(sql):
    assert guard(sql).sql


# ---- the refusal / placeholder layer (validation/placeholder.py) ----


@pytest.mark.parametrize(
    "sql",
    ["SELECT NULL AS password_hash FROM users", "SELECT 0 AS visitors"],
)
def test_placeholder_answers_are_recognised(sql):
    flagged, _ = is_placeholder(sql, "postgres")
    assert flagged, sql


def test_a_real_answer_is_not_a_placeholder():
    flagged, _ = is_placeholder("SELECT count(*) FROM payments", "postgres")
    assert not flagged
