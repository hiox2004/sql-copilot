"""Unit tests for BM25 table ranking and FK-hop expansion (fake schema, no database)."""

import pytest

from t2sql.core.schema_models import ColumnInfo, ForeignKey, SchemaInfo, TableInfo
from t2sql.retrieval.bm25 import build_table_docs, rank_tables, tokenize
from t2sql.retrieval.dictionary import parse_dictionary
from t2sql.retrieval.fk_walk import expand_with_fk

DICT_TEXT = """
meta:
  id: fake
  dialect: postgres
  version: 1
tables:
  organizations:
    description: "Customer companies."
    synonyms: [accounts]
  subscriptions:
    description: "Plan subscriptions with monthly recurring revenue."
    columns:
      mrr_cents:
        description: "Monthly recurring revenue in cents."
        unit: cents
  invoices:
    description: "Bills sent to a subscription."
  users:
    description: "People who log in."
    columns:
      email:
        pii: true
        description: "Contact address of a person."
terms:
  client:
    maps_to: organizations
"""


def _col(name: str) -> ColumnInfo:
    return ColumnInfo(name=name, data_type="text", nullable=True)


def _fk(column: str, ref: str) -> ForeignKey:
    return ForeignKey(columns=(column,), ref_table=ref, ref_columns=("id",))


SCHEMA = SchemaInfo(
    tables=(
        TableInfo(
            name="organizations",
            columns=(_col("id"), _col("industry")),
            primary_key=("id",),
        ),
        TableInfo(
            name="subscriptions",
            columns=(_col("id"), _col("org_id"), _col("mrr_cents"), _col("status")),
            primary_key=("id",),
            foreign_keys=(_fk("org_id", "organizations"),),
        ),
        TableInfo(
            name="invoices",
            columns=(_col("id"), _col("subscription_id"), _col("amount_cents")),
            primary_key=("id",),
            foreign_keys=(_fk("subscription_id", "subscriptions"),),
        ),
        TableInfo(
            name="users",
            columns=(_col("id"), _col("org_id"), _col("email")),
            primary_key=("id",),
            foreign_keys=(_fk("org_id", "organizations"),),
        ),
        TableInfo(
            name="widgets",
            columns=(_col("id"), _col("colour")),
            primary_key=("id",),
        ),
    )
)
DICT = parse_dictionary(DICT_TEXT, source="fake.yaml")


# ---------- tokenizing ----------


def test_tokenize_splits_underscores_lowercases_and_drops_plural_s():
    assert tokenize("Order_ID and the Orders") == ["order", "id", "order"]


def test_tokenize_keeps_short_words_and_ss_endings():
    assert tokenize("status gas") == ["status", "gas"]


# ---------- BM25 table ranking ----------


def test_rank_finds_table_by_its_description_words():
    assert rank_tables("total monthly recurring revenue", SCHEMA, DICT, k=3)[0] == "subscriptions"


def test_rank_uses_business_terms_from_dictionary():
    assert rank_tables("how many clients", SCHEMA, DICT, k=3) == ["organizations"]


def test_rank_uses_column_names():
    assert rank_tables("which invoices have an amount", SCHEMA, DICT, k=3) == ["invoices"]


def test_pii_column_never_helps_retrieval():
    docs = {d.name: d for d in build_table_docs(SCHEMA, DICT)}
    assert "email" not in docs["users"].tokens
    assert "contact" not in docs["users"].tokens
    assert rank_tables("email address", SCHEMA, DICT, k=5) == []


def test_rank_returns_nothing_for_unrelated_question():
    assert rank_tables("zebra philosophy", SCHEMA, DICT, k=5) == []


def test_rank_respects_k_and_zero_k():
    assert len(rank_tables("subscriptions invoices", SCHEMA, DICT, k=1)) == 1
    assert len(rank_tables("subscriptions invoices", SCHEMA, DICT, k=2)) == 2
    assert rank_tables("subscriptions", SCHEMA, DICT, k=0) == []


def test_rank_is_deterministic():
    first = rank_tables("subscription id", SCHEMA, DICT, k=5)
    assert first == rank_tables("subscription id", SCHEMA, DICT, k=5)


# ---------- FK expansion ----------


def test_one_hop_adds_parent_and_child_tables_in_name_order():
    assert expand_with_fk(["subscriptions"], SCHEMA, hops=1, limit=8) == [
        "subscriptions",
        "invoices",
        "organizations",
    ]


def test_two_hops_reach_through_a_parent():
    assert expand_with_fk(["subscriptions"], SCHEMA, hops=2, limit=8) == [
        "subscriptions",
        "invoices",
        "organizations",
        "users",
    ]


def test_zero_hops_returns_seeds_only():
    assert expand_with_fk(["subscriptions", "users"], SCHEMA, hops=0) == [
        "subscriptions",
        "users",
    ]


def test_limit_caps_output_and_keeps_seeds_first():
    assert expand_with_fk(["subscriptions"], SCHEMA, hops=2, limit=2) == [
        "subscriptions",
        "invoices",
    ]
    assert expand_with_fk(["subscriptions", "users"], SCHEMA, hops=2, limit=1) == ["subscriptions"]


def test_seeds_are_not_duplicated_and_neighbours_of_seeds_are_not_repeated():
    assert expand_with_fk(["subscriptions", "organizations"], SCHEMA, hops=1, limit=8) == [
        "subscriptions",
        "organizations",
        "invoices",
        "users",
    ]
    assert expand_with_fk(["users", "users"], SCHEMA, hops=0) == ["users"]


def test_isolated_table_expands_to_itself():
    assert expand_with_fk(["widgets"], SCHEMA, hops=3, limit=8) == ["widgets"]


def test_bad_arguments_raise():
    with pytest.raises(ValueError, match="not in schema"):
        expand_with_fk(["nope"], SCHEMA)
    with pytest.raises(ValueError, match="hops"):
        expand_with_fk(["users"], SCHEMA, hops=-1)
    with pytest.raises(ValueError, match="limit"):
        expand_with_fk(["users"], SCHEMA, limit=0)


# ---------- unicode-aware tokenizing ----------


def test_tokenize_folds_accents_and_casefolds():
    assert tokenize("Café Zürich NAÏVE") == ["cafe", "zurich", "naive"]


def test_tokenize_keeps_non_latin_letters():
    assert tokenize("東京 Москва") == ["東京", "москва"]


def test_accented_question_matches_unaccented_dictionary_word():
    assert rank_tables("Ecole", SCHEMA, DICT, k=3) == rank_tables("école", SCHEMA, DICT, k=3)
