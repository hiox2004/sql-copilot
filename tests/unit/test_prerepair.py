"""Deterministic column pre-repair, tested on a fake schema (no database)."""

from dataclasses import dataclass

from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.validation.prerepair import extract_bad_identifier, prerepair

DIALECT = "postgres"  # sqlglot's name, used only by tests; the module never names a dialect


def _col(name: str) -> ColumnInfo:
    return ColumnInfo(name=name, data_type="text", nullable=True)


SCHEMA = SchemaInfo(
    tables=(
        TableInfo(
            name="orders",
            columns=(
                _col("id"),
                _col("customer_id"),
                _col("total_cents"),
                _col("created_at"),
                _col("status"),
            ),
        ),
        TableInfo(
            name="customers",
            columns=(_col("id"), _col("full_name"), _col("email"), _col("phone_number")),
        ),
        TableInfo(
            name="invoices",
            columns=(_col("id"), _col("invoice_date"), _col("amount_cents")),
        ),
    )
)


@dataclass(frozen=True)
class FakeDictionary:
    blocked_columns: frozenset[tuple[str, str]] = frozenset()


NO_PII = FakeDictionary()
PHONE_PII = FakeDictionary(frozenset({("customers", "phone_number")}))


def test_renames_single_clear_match() -> None:
    result = prerepair(
        "SELECT status, total_cent FROM orders",
        'column "total_cent" does not exist',
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="total_cent",
    )
    assert result.sql == "SELECT status, total_cents FROM orders"


def test_keeps_qualifier_and_alias() -> None:
    result = prerepair(
        "SELECT o.created_on FROM orders AS o",
        "",
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="created_on",
    )
    assert result.sql == "SELECT o.created_at FROM orders AS o"


def test_alias_qualifier_limits_candidates_to_that_table() -> None:
    # "amount_cent" matches invoices.amount_cents, but the qualifier points at orders.
    result = prerepair(
        "SELECT o.amount_cent FROM orders AS o JOIN invoices AS i ON i.id = o.id",
        "",
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="amount_cent",
    )
    assert result.sql is None


def test_ambiguous_candidates_return_none() -> None:
    schema = SchemaInfo(
        tables=(
            TableInfo(name="a", columns=(_col("user_name"),)),
            TableInfo(name="b", columns=(_col("user_names"),)),
        )
    )
    result = prerepair(
        "SELECT user_nam FROM a JOIN b ON TRUE",
        "",
        schema,
        NO_PII,
        DIALECT,
        bad_identifier="user_nam",
    )
    assert result.sql is None
    assert "candidates" in result.note


def test_pii_column_is_never_chosen() -> None:
    blocked = PHONE_PII
    result = prerepair(
        "SELECT phone_numbr FROM customers",
        "",
        SCHEMA,
        blocked,
        DIALECT,
        bad_identifier="phone_numbr",
    )
    assert result.sql is None
    open_result = prerepair(
        "SELECT phone_numbr FROM customers",
        "",
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="phone_numbr",
    )
    assert open_result.sql == "SELECT phone_number FROM customers"


def test_string_literal_is_not_rewritten() -> None:
    result = prerepair(
        "SELECT total_cent FROM orders WHERE status = 'total_cent'",
        "",
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="total_cent",
    )
    assert result.sql == "SELECT total_cents FROM orders WHERE status = 'total_cent'"


def test_unparsable_sql_returns_none() -> None:
    result = prerepair(
        "SELECT FROM WHERE ((",
        "",
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="total_cent",
    )
    assert result.sql is None


def test_extracts_identifier_from_error_with_patterns() -> None:
    patterns = [r'column "([A-Za-z_]\w*)" does not exist']
    assert extract_bad_identifier('column "total_cent" does not exist', patterns) == "total_cent"
    assert extract_bad_identifier("some other error", patterns) is None


def test_no_patterns_and_no_identifier_returns_none() -> None:
    result = prerepair(
        "SELECT total_cent FROM orders",
        'column "total_cent" does not exist',
        SCHEMA,
        NO_PII,
        DIALECT,
    )
    assert result.sql is None


def test_unit_changing_rename_is_refused() -> None:
    # total_amount -> total_cents would silently make the sum 100x too big: must be refused.
    result = prerepair(
        "SELECT SUM(total_amount) FROM orders",
        "",
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="total_amount",
    )
    assert result.sql is None


def test_plural_is_still_fixed() -> None:
    result = prerepair(
        "SELECT statuses FROM orders",
        "",
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="statuses",
    )
    assert result.sql == "SELECT status FROM orders"


def test_plain_typo_is_still_fixed() -> None:
    result = prerepair(
        "SELECT SUM(custmer_id) FROM orders",
        "",
        SCHEMA,
        NO_PII,
        DIALECT,
        bad_identifier="custmer_id",
    )
    assert result.sql == "SELECT SUM(customer_id) FROM orders"
