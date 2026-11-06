"""PII must not leak into the BM25 index through dictionary text (fake dictionary, no database)."""

from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.retrieval.bm25 import build_table_docs, rank_tables
from t2sql.retrieval.dictionary import parse_dictionary

DICT_TEXT = """
meta:
  id: fake
  dialect: postgres
  version: 1
tables:
  users:
    description: "People who log in, reached by their email address."
    synonyms: [mailing list]
    columns:
      email:
        pii: true
        description: "Contact address of a person."
      plan_name:
        description: "Name of the plan."
  full_people:
    description: "Staff directory with full name and badge data."
    columns:
      full_name:
        pii: true
terms:
  contact email:
    maps_to: users
    note: "Use the email column of users for outreach."
  seats:
    maps_to: users
    note: "Licensed seats per account."
"""


def _col(name: str) -> ColumnInfo:
    return ColumnInfo(name=name, data_type="text", nullable=True)


SCHEMA = SchemaInfo(
    tables=(
        TableInfo(
            name="users",
            columns=(_col("id"), _col("email"), _col("plan_name")),
            primary_key=("id",),
        ),
        TableInfo(
            name="full_people",
            columns=(_col("id"), _col("full_name")),
            primary_key=("id",),
        ),
        TableInfo(name="widgets", columns=(_col("id"), _col("colour")), primary_key=("id",)),
    )
)
DICT = parse_dictionary(DICT_TEXT, source="fake.yaml")


def _doc_tokens(table: str) -> set[str]:
    docs = {d.name: d for d in build_table_docs(SCHEMA, DICT)}
    return set(docs[table].tokens)


def test_pii_word_in_table_description_is_not_indexed():
    # "email" appears only in users' description (the column itself is PII and never indexed).
    assert "email" not in _doc_tokens("users")


def test_pii_word_in_term_note_is_not_indexed_but_term_is_kept_when_clean():
    tokens = _doc_tokens("users")
    assert "outreach" not in tokens  # note mentions the PII column "email": dropped whole
    assert "seat" in tokens  # clean note on the same table still indexed


def test_pii_word_in_synonym_is_dropped_only_when_it_is_the_pii_name():
    # full_people's description mentions "full name", which is its PII column: dropped.
    assert "staff" not in _doc_tokens("full_people")
    assert "badge" not in _doc_tokens("full_people")


def test_query_for_pii_word_does_not_rank_the_table():
    assert "users" not in rank_tables("email", SCHEMA, DICT, k=3)
    assert "full_people" not in rank_tables("badge", SCHEMA, DICT, k=3)


def test_clean_dictionary_text_still_finds_the_table():
    assert rank_tables("seats", SCHEMA, DICT, k=3) == ["users"]
    assert rank_tables("plan", SCHEMA, DICT, k=3) == ["users"]


def test_table_name_is_still_indexed_even_when_its_description_is_dropped():
    assert "full" in _doc_tokens("full_people")  # from the table name
