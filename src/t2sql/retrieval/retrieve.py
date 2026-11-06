"""Pick the tables to show the model: BM25 seeds, then a bounded foreign-key walk."""

from __future__ import annotations

from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import SchemaInfo
from t2sql.retrieval.bm25 import rank_tables
from t2sql.retrieval.fk_walk import expand_with_fk

RETRIEVAL_MIN_TABLES = 8  # schemas with more tables than this use retrieval


def select_tables(
    question: str,
    schema: SchemaInfo,
    dictionary: Dictionary,
    k: int = 3,
    hops: int = 1,
    limit: int = 6,
) -> list[str]:
    """Top-k BM25 tables plus FK neighbours, at most `limit` names. Empty if nothing matches."""
    seeds = rank_tables(question, schema, dictionary, k)
    if not seeds:
        return []
    return expand_with_fk(seeds, schema, hops=hops, limit=limit)
