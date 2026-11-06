"""Pick the tables to show the model: BM25 seeds, then a bounded foreign-key walk."""

from __future__ import annotations

from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import SchemaInfo
from t2sql.retrieval.bm25 import bm25_scores, build_table_docs, rank_tables, tokenize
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


FALLBACK_DETAILED = 4  # tables shown with full columns when retrieval finds nothing
_PREFIX = 5  # relaxed match: a question word and a table word share their first 5 letters


def relaxed_tables(question: str, schema: SchemaInfo, dictionary: Dictionary, k: int) -> list[str]:
    """BM25 with prefix matching: each question word also matches index words that start with its
    first 5 letters (subscription / subscriptions / subscribers). Up to k names, best first."""
    docs = build_table_docs(schema, dictionary)
    vocab = {tok for doc in docs for tok in doc.tokens}
    query: list[str] = []
    for word in tokenize(question):
        query.append(word)
        if len(word) >= _PREFIX:
            stem = word[:_PREFIX]
            query.extend(tok for tok in vocab if tok.startswith(stem))
    scores = bm25_scores(query, docs)
    ranked = sorted((n for n, s in scores.items() if s > 0), key=lambda n: (-scores[n], n))
    return ranked[:k]


def core_tables(schema: SchemaInfo, k: int) -> list[str]:
    """The k tables with the most foreign-key links (either direction); ties by name."""
    degree: dict[str, set[str]] = {t.name: set() for t in schema.tables}
    for table in schema.tables:
        for fk in table.foreign_keys:
            if fk.ref_table in degree and fk.ref_table != table.name:
                degree[table.name].add(fk.ref_table)
                degree[fk.ref_table].add(table.name)
    return sorted(degree, key=lambda n: (-len(degree[n]), n))[:k]


def fallback_tables(question: str, schema: SchemaInfo, dictionary: Dictionary) -> list[str]:
    """Used when select_tables finds nothing: the relaxed-match tables, or if none match, the
    most-connected core tables. Always at most FALLBACK_DETAILED names, never the whole schema."""
    picked = relaxed_tables(question, schema, dictionary, FALLBACK_DETAILED)
    return picked or core_tables(schema, FALLBACK_DETAILED)


def select_tables_with_reason(
    question: str, schema: SchemaInfo, dictionary: Dictionary
) -> tuple[list[str], bool]:
    """(tables, fallback). fallback=True when select_tables found nothing and the fallback set
    was used instead. The fallback set is never empty for a non-empty schema."""
    picked = select_tables(question, schema, dictionary)
    if picked:
        return picked, False
    return fallback_tables(question, schema, dictionary), True
