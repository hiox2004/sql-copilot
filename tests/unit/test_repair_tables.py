"""Retry widening: a table retrieval dropped is added back when the database error names it."""

from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.validation.verify import repair_hint, widen_tables

BLOCKED = {("users", "email")}  # personal column: must never be matched or shown


def t(name, *cols):
    return TableInfo(name, tuple(ColumnInfo(c, "text", False) for c in cols))


def schema(*extra):
    return SchemaInfo(
        (
            t("subscriptions", "id", "org_id", "status"),
            t("users", "id", "email", "org_id"),
            t("orders", "id", "customer_id", "total_cents"),
            t("invoices", "id", "total_cents"),
            *extra,
        )
    )


def test_dropped_table_named_by_error_is_added_back():
    widened = widen_tables(
        'relation "invoices" does not exist', schema(), shown={"orders"}, blocked_columns=BLOCKED
    )
    assert widened == ["invoices"]
    hint = repair_hint(
        'relation "invoices" does not exist',
        "SELECT id FROM invoices",
        schema(),
        sqlglot_dialect="",
        blocked_columns=BLOCKED,
        extra_tables=widened,
    )
    assert "invoices was missing from your first context and is added now" in hint
    assert "columns: id, total_cents" in hint


def test_missing_column_adds_tables_that_hold_it_and_stays_bounded():
    many = (t("a1", "org_id"), t("a2", "org_id"), t("a3", "org_id"), t("a4", "org_id"))
    widened = widen_tables(
        'column "org_id" does not exist', schema(*many), shown=set(), blocked_columns=BLOCKED
    )
    assert len(widened) == 3
    assert set(widened) <= {"subscriptions", "users", "a1", "a2", "a3", "a4"}


def test_shown_tables_are_not_added_again():
    widened = widen_tables(
        'column "total_cents" does not exist', schema(), shown={"orders", "invoices"}
    )
    assert widened == []


def test_pii_column_name_never_pulls_in_or_appears_in_hint():
    error = 'column "email" does not exist'
    assert widen_tables(error, schema(), shown={"orders"}, blocked_columns=BLOCKED) == []
    hint = repair_hint(
        error,
        "SELECT email FROM orders",
        schema(),
        sqlglot_dialect="",
        blocked_columns=BLOCKED,
        extra_tables=widen_tables(error, schema(), shown={"orders"}, blocked_columns=BLOCKED),
    )
    assert "email" not in hint


def test_no_change_when_all_tables_already_shown():
    all_names = {"subscriptions", "users", "orders", "invoices"}
    error = 'relation "invoices" does not exist'
    assert widen_tables(error, schema(), shown=all_names, blocked_columns=BLOCKED) == []
    plain = repair_hint(error, "SELECT 1 FROM invoices", schema(), sqlglot_dialect="")
    with_empty = repair_hint(
        error, "SELECT 1 FROM invoices", schema(), sqlglot_dialect="", extra_tables=()
    )
    assert plain == with_empty
