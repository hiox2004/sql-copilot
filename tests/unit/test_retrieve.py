"""select_tables: BM25 seeds + FK expansion on the fake schema from the retrieval-block tests."""

from test_retrieval_blocks import DICT_TEXT, SCHEMA

from t2sql.retrieval.dictionary import parse_dictionary
from t2sql.retrieval.retrieve import select_tables

DICTIONARY = parse_dictionary(DICT_TEXT)


def test_seed_comes_first_and_neighbours_follow():
    out = select_tables("monthly recurring revenue", SCHEMA, DICTIONARY, k=1, hops=1)
    assert out[0] == "subscriptions"
    assert "organizations" in out


def test_limit_and_no_duplicates():
    out = select_tables("revenue invoices users", SCHEMA, DICTIONARY, k=3, hops=2, limit=3)
    assert len(out) <= 3
    assert len(set(out)) == len(out)


def test_no_match_returns_empty():
    assert select_tables("zzzz qqqq", SCHEMA, DICTIONARY) == []


def test_hops_zero_gives_only_seeds():
    out = select_tables("recurring revenue", SCHEMA, DICTIONARY, k=1, hops=0)
    assert out == ["subscriptions"]


# --- fallback (no retrieval match): relaxed ranking, core tables, reason flag ---
def _fb_schema():
    from t2sql.core.schema_models import ColumnInfo, ForeignKey, SchemaInfo, TableInfo

    def tbl(name, fks=()):
        return TableInfo(
            name,
            (ColumnInfo("id", "integer", False),),
            foreign_keys=tuple(ForeignKey(("x",), r, ("id",)) for r in fks),
        )

    return SchemaInfo(
        (
            tbl("subscriptions"),
            tbl("invoices", ("subscriptions",)),
            tbl("hub", ("subscriptions", "invoices", "users")),
            tbl("users"),
            tbl("widgets"),
            tbl("gadgets", ("widgets",)),
        )
    )


def _fb_dict():
    from t2sql.retrieval.dictionary import parse_dictionary

    return parse_dictionary(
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
    description: "Plan subscriptions."
"""
    )


def test_relaxed_prefix_match_finds_plural_and_derived_words():
    from t2sql.retrieval.retrieve import relaxed_tables

    # "subscribers" shares its first five letters with the table word "subscriptions"
    picked = relaxed_tables("subscribers last month", _fb_schema(), _fb_dict(), 4)
    assert picked[0] == "subscriptions"


def test_core_tables_rank_by_foreign_key_degree_then_name():
    from t2sql.retrieval.retrieve import core_tables

    assert core_tables(_fb_schema(), 3) == ["hub", "invoices", "subscriptions"]


def test_fallback_uses_core_tables_when_nothing_matches():
    from t2sql.retrieval.retrieve import fallback_tables

    picked = fallback_tables("zzzz qqqq", _fb_schema(), _fb_dict())
    assert picked[0] == "hub" and len(picked) == 4


def test_select_tables_with_reason_flags_fallback(monkeypatch):
    from t2sql.retrieval import retrieve

    monkeypatch.setattr(retrieve, "select_tables", lambda q, s, d: [])
    picked, fell = retrieve.select_tables_with_reason("zzzz", _fb_schema(), _fb_dict())
    assert fell is True and 0 < len(picked) <= 4


def test_select_tables_with_reason_no_fallback_on_match():
    from t2sql.retrieval.retrieve import select_tables_with_reason

    picked, fell = select_tables_with_reason("plan subscriptions", _fb_schema(), _fb_dict())
    assert fell is False and "subscriptions" in picked
