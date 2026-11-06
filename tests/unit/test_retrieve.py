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
