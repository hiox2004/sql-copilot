"""Value hints in the context renderer (fake schema and dictionary, no database).

The default output must stay byte-identical to the pre-hint renderer (prompt v2). Hints are
allowed only for enum-like columns: never pii, never free text, never more than 12 values.
"""

import re
from datetime import UTC, datetime

from t2sql.core.schema_models import ColumnInfo, ForeignKey, SchemaInfo, TableInfo
from t2sql.retrieval.context import (
    MAX_HINT_CHARS_PER_TABLE,
    MAX_HINT_VALUES,
    render_context,
    render_tables,
)
from t2sql.retrieval.dictionary import parse_dictionary

DICT_TEXT = """
meta:
  id: fake
  dialect: postgres
  version: 1
global_rules:
  - id: r1
    text: "Only SELECT."
tables:
  subscriptions:
    description: "Plan subscriptions."
    columns:
      status:
        values:
          active: "Billing now."
          canceled: "Ended."
      mrr_cents:
        description: "Monthly recurring revenue in cents."
        unit: cents
  users:
    description: "People who log in."
    columns:
      email:
        pii: true
      role:
        description: "Job role."
        values:
          admin: "Administrator."
"""

SCHEMA = SchemaInfo(
    tables=(
        TableInfo(
            name="subscriptions",
            columns=(
                ColumnInfo(name="id", data_type="integer", nullable=False),
                ColumnInfo(
                    name="status",
                    data_type="character varying",
                    nullable=False,
                    enum_values=("active", "past_due", "trialing", "canceled"),
                ),
                ColumnInfo(name="mrr_cents", data_type="integer", nullable=False),
                ColumnInfo(
                    name="plan",
                    data_type="character varying",
                    nullable=False,
                    enum_values=tuple(f"plan_{i}" for i in range(13)),
                ),
            ),
            primary_key=("id",),
        ),
        TableInfo(
            name="users",
            columns=(
                ColumnInfo(name="id", data_type="integer", nullable=False),
                ColumnInfo(
                    name="email",
                    data_type="character varying",
                    nullable=False,
                    enum_values=("x@example.com",),
                ),
                ColumnInfo(name="role", data_type="character varying", nullable=False),
                ColumnInfo(name="bio", data_type="text", nullable=True),
            ),
            primary_key=("id",),
            foreign_keys=(
                ForeignKey(columns=("id",), ref_table="subscriptions", ref_columns=("id",)),
            ),
        ),
    )
)
DICTIONARY = parse_dictionary(DICT_TEXT)
TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)

# Output of render_context(SCHEMA, DICTIONARY, TODAY) captured from the renderer before
# value_hints existed. If this changes, the default prompt changed too.
PRE_HINT_OUTPUT = """\
## Business rules
- Only SELECT.

## Tables
TABLE subscriptions(id integer, status varchar, mrr_cents integer, plan varchar)\
 -- Plan subscriptions.
  status values: active = Billing now.; canceled = Ended.
  mrr_cents is money in cents
TABLE users(id integer, role varchar, bio text) -- People who log in.
  FK id -> subscriptions(id)
  role values: admin = Administrator.

## Business metrics (reference SQL)
"""


def test_default_output_is_byte_identical_to_pre_hint_renderer():
    assert render_context(SCHEMA, DICTIONARY, TODAY) == PRE_HINT_OUTPUT


def test_explicit_false_equals_default():
    assert render_context(SCHEMA, DICTIONARY, TODAY, value_hints=False) == render_context(
        SCHEMA, DICTIONARY, TODAY
    )


def test_hints_add_allowed_values_to_enum_column():
    text = render_context(SCHEMA, DICTIONARY, TODAY, value_hints=True)
    assert "status varchar in {active, past_due, trialing, canceled}" in text


def test_pii_column_never_gets_hints_even_with_check_values():
    text = render_context(SCHEMA, DICTIONARY, TODAY, value_hints=True)
    assert "email" not in text
    assert "x@example.com" not in text


def test_free_text_column_never_gets_hints():
    text = render_context(SCHEMA, DICTIONARY, TODAY, value_hints=True)
    assert "bio text" in text
    assert "bio text in" not in text


def test_cap_of_twelve_values_drops_wide_columns():
    text = render_context(SCHEMA, DICTIONARY, TODAY, value_hints=True)
    assert "plan varchar" in text  # 13 values: no hint at all
    assert "plan_0" not in text


def test_no_hint_ever_lists_more_than_the_cap():
    text = render_context(SCHEMA, DICTIONARY, TODAY, value_hints=True)
    for match in re.finditer(r"in \{([^}]*)\}", text):
        assert len(match.group(1).split(", ")) <= MAX_HINT_VALUES


def test_per_table_char_budget_is_enforced():
    cols = [
        ColumnInfo(
            name=f"c{i}",
            data_type="character varying",
            nullable=False,
            enum_values=tuple(f"value_{i}_{j}" for j in range(10)),
        )
        for i in range(20)
    ]
    schema = SchemaInfo(tables=(TableInfo(name="wide", columns=tuple(cols)),))
    dictionary = parse_dictionary(
        "meta: {id: fake, dialect: postgres, version: 1}\n"
        'tables:\n  wide:\n    description: "Wide table."\n'
    )
    text = render_tables(schema, dictionary, value_hints=True)
    hint_chars = sum(len(m.group(0)) for m in re.finditer(r"in \{[^}]*\}", text))
    assert 0 < hint_chars <= MAX_HINT_CHARS_PER_TABLE
    assert "c19 varchar" in text  # later columns still render, just without a hint


def test_catalog_lists_every_table_name_once_with_first_sentence_only():
    from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
    from t2sql.retrieval.context import render_catalog
    from t2sql.retrieval.dictionary import parse_dictionary

    schema = SchemaInfo(
        (
            TableInfo("subscriptions", (ColumnInfo("id", "integer", False),)),
            TableInfo("people", (ColumnInfo("id", "integer", False),)),
        )
    )
    dictionary = parse_dictionary(
        """
meta:
  id: fake
  dialect: postgres
  version: 1
global_rules:
  - id: r1
    text: "Only SELECT."
tables:
  subscriptions:
    description: "Plan subscriptions. Also covers trials."
  people:
    description: "Users who log in."
    columns:
      email:
        pii: true
"""
    )
    lines = render_catalog(schema, dictionary).split("\n")
    assert lines == ["subscriptions: Plan subscriptions", "people: Users who log in"]


def test_catalog_drops_description_that_names_a_pii_column_and_never_shows_columns():
    from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
    from t2sql.retrieval.context import render_catalog
    from t2sql.retrieval.dictionary import parse_dictionary

    schema = SchemaInfo(
        (
            TableInfo(
                "people",
                (ColumnInfo("email", "text", False), ColumnInfo("id", "integer", False)),
            ),
        )
    )
    dictionary = parse_dictionary(
        """
meta:
  id: fake
  dialect: postgres
  version: 1
global_rules:
  - id: r1
    text: "Only SELECT."
tables:
  people:
    description: "Contacts, found by email address."
    columns:
      email:
        pii: true
"""
    )
    text = render_catalog(schema, dictionary)
    assert text == "people"  # description leaked a PII column name, so only the name is shown
    assert "email" not in text


def test_default_context_has_no_catalog_section():
    from datetime import UTC, datetime

    from tests.unit.test_value_hints_flag import DICTIONARY, SCHEMA

    from t2sql.retrieval.context import render_context

    today = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    assert "All tables (names only)" not in render_context(SCHEMA, DICTIONARY, today, None)
