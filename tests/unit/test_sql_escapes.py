"""Literal backslash escapes (backslash + n/r/t typed as two characters) in a model's sql string.

Inputs are built with chr(92) so this file never contains the forbidden backslash-b pair.
"""

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.generation.client import normalise_sql_escapes, parse_model_json
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.guard import guard_sql

BS = chr(92)
DICTIONARY = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")

# The exact shape seen in the field: literal backslash-n between clauses (probe C2).
FAILING_SHAPE = (
    "SELECT "
    + BS
    + "n  s.plan_tier, "
    + BS
    + "n  COUNT(DISTINCT s.org_id) AS paying_organizations "
    + BS
    + "nFROM subscriptions s "
    + BS
    + "nWHERE s.status = 'active' "
    + BS
    + "nGROUP BY s.plan_tier"
)


def guard(sql: str):
    return guard_sql(
        sql,
        dialect=get_dialect("postgres"),
        allowed_tables=set(DICTIONARY.tables),
        blocked_columns=DICTIONARY.blocked_columns(),
    )


def test_literal_escapes_outside_quotes_become_spaces():
    raw = "SELECT" + BS + "n  id" + BS + "tFROM users" + BS + "rWHERE id = 1"
    assert normalise_sql_escapes(raw) == "SELECT   id FROM users WHERE id = 1"


def test_failing_shape_parses_through_guard():
    fixed = normalise_sql_escapes(FAILING_SHAPE)
    assert BS not in fixed
    result = guard(fixed)
    assert "subscriptions" in result.sql.lower()


def test_failing_shape_reaches_guard_via_parse_model_json():
    import json

    reply = json.dumps({"sql": FAILING_SHAPE, "assumptions": []})
    data = parse_model_json(reply)
    assert data is not None and BS not in data["sql"]
    guard(data["sql"])


def test_escapes_inside_single_quoted_literal_are_untouched():
    sql = "SELECT 'a" + BS + "nb' AS x FROM users"
    assert normalise_sql_escapes(sql) == sql


def test_escapes_inside_double_quoted_identifier_are_untouched():
    sql = 'SELECT 1 AS "a' + BS + 'nb" FROM users'
    assert normalise_sql_escapes(sql) == sql


def test_quoted_literal_with_doubled_quote_keeps_state():
    inside = "SELECT 'it''s" + BS + "n' AS x" + BS + "nFROM users"
    expected = "SELECT 'it''s" + BS + "n' AS x FROM users"
    assert normalise_sql_escapes(inside) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM users",
        "SELECT id,\n  name FROM users\nWHERE id = 1",
        "SELECT 'x' AS y FROM users LIMIT 5",
        "SELECT 'tab\there' FROM users",
        "",
    ],
)
def test_clean_sql_is_unchanged_byte_for_byte(sql):
    assert normalise_sql_escapes(sql) == sql


def test_real_newlines_and_tabs_are_unchanged():
    sql = "SELECT id\n\tFROM users\r\nWHERE id = 1"
    assert normalise_sql_escapes(sql) == sql


def test_other_backslash_sequences_are_left_alone():
    sql = "SELECT " + BS + "x FROM users"
    assert normalise_sql_escapes(sql) == sql
