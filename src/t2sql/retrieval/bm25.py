"""Pure-python BM25 ranking of tables for a question (no external dependencies).

Each table becomes a "document": its name, its dictionary description and synonyms, the business
terms that point at it, and the names and descriptions of its NON-PII columns. PII columns are
dropped before tokenizing, so their names never influence retrieval (or reach the prompt).

BM25 scores how well a document matches the question's words, weighting rare words more and
correcting for document length. Ties are broken by table name so results are deterministic.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import SchemaInfo

K1 = 1.5
B = 0.75

# Words that carry no table-identifying meaning. Kept short on purpose.
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how", "in", "is", "it",
        "list", "many", "me", "of", "on", "or", "show", "the", "to", "was", "were", "what",
        "which", "who", "with", "per", "all", "each", "give", "find", "tell", "number",
    }
)  # fmt: skip

# Any letter or digit in any script (\w minus underscore). Accents are folded before matching.
_WORD = re.compile(r"[^\W_]+")


def _fold(text: str) -> str:
    """Casefold, then split accents off letters (NFKD) and drop the combining marks."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


@dataclass(frozen=True)
class TableDoc:
    name: str
    tokens: tuple[str, ...]


def tokenize(text: str) -> list[str]:
    """Lowercase words, split on anything non-alphanumeric (so `order_id` -> order, id).

    A trailing 's' is dropped so "orders" and "order" match. The same rule applies to questions
    and documents, so the normalisation cannot make the two sides disagree.
    """
    tokens: list[str] = []
    for word in _WORD.findall(_fold(text)):
        if word in _STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
            word = word[:-1]
        tokens.append(word)
    return tokens


def _contains_run(tokens: tuple[str, ...], run: tuple[str, ...]) -> bool:
    """True when `run` appears as consecutive tokens inside `tokens`."""
    n = len(run)
    return bool(run) and any(tokens[i : i + n] == run for i in range(len(tokens) - n + 1))


def build_table_docs(schema: SchemaInfo, dictionary: Dictionary) -> list[TableDoc]:
    """One document per table in the schema, sorted by table name.

    Dictionary text about a table (its description, synonyms, business terms and their notes) is
    dropped whole if it mentions one of that table's PII column names. Only the names and
    descriptions of non-PII columns are indexed, as before.
    """
    terms_by_table: dict[str, list[str]] = {}
    for term, spec in dictionary.terms.items():
        parts = [term] + ([spec.note] if spec.note else [])
        terms_by_table.setdefault(spec.maps_to, []).extend(parts)

    docs: list[TableDoc] = []
    for table in sorted(schema.tables, key=lambda t: t.name):
        entry = dictionary.tables.get(table.name)
        pii_runs: list[tuple[str, ...]] = []
        if entry is not None:
            for col_name, dict_col in entry.columns.items():
                if dict_col.pii:
                    run = tuple(tokenize(col_name))
                    if run:
                        pii_runs.append(run)

        def leaks(part: str, runs: list[tuple[str, ...]] = pii_runs) -> bool:
            tokens = tuple(tokenize(part))
            return any(_contains_run(tokens, run) for run in runs)

        candidates: list[str] = []
        if entry is not None:
            candidates.append(entry.description)
            candidates.extend(entry.synonyms)
        candidates.extend(terms_by_table.get(table.name, []))
        parts: list[str] = [table.name]  # table names are schema identifiers, not dictionary text
        parts.extend(p for p in candidates if not leaks(p))
        for col in table.columns:
            dict_col = entry.columns.get(col.name) if entry is not None else None
            if dict_col is not None and dict_col.pii:
                continue  # PII columns never enter the index
            parts.append(col.name)
            if dict_col is not None and dict_col.description and not leaks(dict_col.description):
                parts.append(dict_col.description)
        tokens = tuple(tok for part in parts for tok in tokenize(part))
        docs.append(TableDoc(name=table.name, tokens=tokens))
    return docs


def bm25_scores(query_tokens: list[str], docs: list[TableDoc]) -> dict[str, float]:
    """BM25 score per document name. Documents sharing no query word score 0."""
    if not docs or not query_tokens:
        return {d.name: 0.0 for d in docs}
    n_docs = len(docs)
    doc_freq: Counter[str] = Counter()
    for doc in docs:
        doc_freq.update(set(doc.tokens))
    avg_len = sum(len(d.tokens) for d in docs) / n_docs or 1.0

    scores: dict[str, float] = {}
    query_terms = set(query_tokens)
    for doc in docs:
        counts = Counter(doc.tokens)
        length = len(doc.tokens)
        score = 0.0
        for term in query_terms:
            tf = counts.get(term, 0)
            if tf == 0:
                continue
            df = doc_freq[term]
            idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
            norm = tf + K1 * (1 - B + B * length / avg_len)
            score += idf * tf * (K1 + 1) / norm
        scores[doc.name] = score
    return scores


def rank_tables(question: str, schema: SchemaInfo, dictionary: Dictionary, k: int) -> list[str]:
    """Up to k table names, best match first. Tables with no matching word are never returned."""
    if k <= 0:
        return []
    docs = build_table_docs(schema, dictionary)
    scores = bm25_scores(tokenize(question), docs)
    ranked = sorted(
        (name for name, score in scores.items() if score > 0),
        key=lambda name: (-scores[name], name),
    )
    return ranked[:k]
